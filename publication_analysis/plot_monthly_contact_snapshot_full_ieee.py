#!/usr/bin/env python3
r"""
Reads the same converted temporal contact .txt used by network_stats.py, clipping
contact intervals exactly to the selected UTC calendar month. The full contact graph is rendered by default, with all contact-participating
patients and all patient-patient edges. An optional subset can be requested.

IMPORTANT: the converted contact graph identifies contact-participating patients;
this standalone visualization does NOT reproduce the statistics DLL's complete
hospital-presence node mask. Thus its full counts are contact-participating counts,
NOT the 'num_nodes' or connected-components statistic of network_stats.py.
Do not use this visualizer to recompute the published network statistics.

Typical use, PowerShell (from shuffle_git):
  py .\plot_monthly_contact_snapshot_ieee.py .\NHSN_unit_dataset\2000_NHSN_sequences.txt --month 2020-04
  py .\plot_monthly_contact_snapshot_ieee.py '.\NHSN_unit_dataset\generated\Year + Month\0.txt' --month 2020-04

Requires: pip install matplotlib networkx numpy
"""
from __future__ import annotations
import argparse
import csv
import json
import math
import re
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path


def month_bounds(value):
    if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', value):
        raise ValueError('Expected --month YYYY-MM')
    year, month = map(int, value.split('-'))
    a = datetime(year, month, 1, tzinfo=timezone.utc)
    b = datetime(year+1, 1, 1, tzinfo=timezone.utc) if month == 12 else datetime(year, month+1, 1, tzinfo=timezone.utc)
    return a, b


def load_full_graph(path, start, end):
    import networkx as nx
    graph = nx.Graph()
    counts = {'interval_records': 0, 'overlapping_intervals': 0, 'self_intervals': 0, 'header_nodes': 0}
    # Accumulate clipped overlap durations, as in the uploaded script's graph mode.
    pairs = defaultdict(float)
    t0, t1 = start.timestamp(), end.timestamp()
    with path.open(encoding='utf-8-sig', errors='replace') as f:
        for line_no, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            if s.startswith('NODE_LIST'):
                counts['header_nodes'] = len(s.split())-1
                continue
            counts['interval_records'] += 1
            fields = [x.strip() for x in s.rstrip(';').split(',')]
            if len(fields) != 4:
                raise ValueError(f'{path}:{line_no}: expected four comma-separated fields')
            u, v = int(fields[0]), int(fields[1])
            a = datetime.fromisoformat(fields[2].replace('Z', '+00:00')).timestamp()
            b = datetime.fromisoformat(fields[3].replace('Z', '+00:00')).timestamp()
            length = min(t1, b) - max(t0, a)
            if length <= 0:
                continue
            if u == v:
                counts['self_intervals'] += 1
                continue
            counts['overlapping_intervals'] += 1
            pairs[(min(u, v), max(u, v))] += length
    graph.add_weighted_edges_from((u,v,w) for (u,v),w in pairs.items())
    return graph, counts


def select_visual_nodes(graph, max_nodes, seed):
    """Deterministic breadth-first sample around high-strength seeds.

    For clarity this is a NODE-INDUCED subset, not a random-sample statistical
    estimator. Full graph is untouched; display subset is explicitly labeled.
    """
    if graph.number_of_nodes() <= max_nodes:
        return graph.copy(), 'all contact-participating patients'
    import networkx as nx
    # Start with a hub in the largest component, then use a limited BFS expansion.
    components = sorted(nx.connected_components(graph), key=lambda c:(-len(c),min(c)))
    main = components[0]
    strength = graph.degree(weight='weight')
    anchor = max(main, key=lambda node: (strength[node], -node))
    chosen = {anchor}
    queue = deque([anchor])
    while queue and len(chosen) < max_nodes:
        x = queue.popleft()
        neighbors = sorted(graph.neighbors(x), key=lambda n:(-strength[n], n))
        for y in neighbors:
            if y not in chosen:
                chosen.add(y)
                queue.append(y)
                if len(chosen) == max_nodes:
                    break
    # If BFS exhausts an unusually small component, supplement by largest ones.
    for comp in components:
        if len(chosen) >= max_nodes:
            break
        for n in sorted(comp, key=lambda n: (-strength[n], n)):
            chosen.add(n)
            if len(chosen) == max_nodes:
                break
    return graph.subgraph(chosen).copy(), f'illustrative induced subgraph ({len(chosen):,} selected patients)'


def scalable_layout(graph, seed):
    """Deterministic community-tiled coordinates for large real networks.

    This layout shows EVERY node and edge. Positions and colors encode only
    algorithmically detected groups, not hospital unit or physical distance.
    It avoids quadratic-memory force layouts on large graphs.
    """
    import numpy as np
    import networkx as nx
    if graph.number_of_nodes() < 650:
        if graph.number_of_edges():
            communities = list(nx.community.greedy_modularity_communities(graph, weight=None))
            positions = nx.spring_layout(graph, seed=seed, iterations=120, weight=None)
        else:
            communities = [set(graph)]
            positions = nx.circular_layout(graph)
        communities.sort(key=lambda c: (-len(c), min(c)))
        colors = {n: i for i, c in enumerate(communities) for n in c}
        return positions, colors, 'spring'

    # Label propagation runs in roughly linear time with the number of edges.
    communities = list(nx.community.asyn_lpa_communities(graph, weight=None, seed=seed))
    communities.sort(key=lambda c: (-len(c), min(c)))
    # Layout group disks in non-overlapping horizontal rows.
    radii = [max(1.0, math.sqrt(len(c)) * 0.28) for c in communities]
    width_goal = max(8.0, 2.8 * math.sqrt(sum(r*r for r in radii)))
    positions = {}
    membership = {}
    x, y, row_height = 0.0, 0.0, 0.0
    golden_angle = math.pi * (3.0 - math.sqrt(5.0))
    for idx, (community, r) in enumerate(zip(communities, radii)):
        if x and x + 2*r > width_goal:
            x, y, row_height = 0.0, y + row_height + 0.8, 0.0
        cx, cy = x+r, y+r
        ordered = sorted(community, key=lambda n: (-graph.degree(n), n))
        for j, node in enumerate(ordered):
            rad = r * 0.94 * math.sqrt((j+0.4)/(len(ordered)+0.5))
            theta = j * golden_angle
            positions[node] = (cx + rad*math.cos(theta), cy + rad*math.sin(theta))
            membership[node] = idx
        x += 2*r + 0.8
        row_height = max(row_height, 2*r)
    return positions, membership, 'community-tiled'


def plot(full, shown, title, note, month, output, seed, dpi, include_title=True):
    import numpy as np
    import networkx as nx
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection

    # Every node remains in the graph; large networks use a scalable, non-geographic layout.
    layout, groups, layout_kind = scalable_layout(shown, seed)
    colors = ['#227C9D','#6B6BA9','#26967F','#B68436','#B06780','#6D8A4D','#6D89A5']
    fig, ax = plt.subplots(figsize=(11.5, 9.3) if shown.number_of_nodes() > 650 else (7.0, 6.3), dpi=dpi)
    fig.patch.set_facecolor('white')
    ax.set_facecolor('white')
    ax.set_axis_off()
    if shown.number_of_edges():
        edges = list(shown.edges(data=True))
        segments = [[layout[a],layout[b]] for a,b,_ in edges]
        weights = np.array([d['weight'] for _,_,d in edges])
        v = np.log1p(weights)
        vmin, vmax = np.quantile(v,[.10,.95])
        vals = np.clip((v-vmin)/max(vmax-vmin,.01),0,1)
        rgba = [(0.37,0.47,0.54,(0.008+0.048*t) if shown.number_of_edges()>30000 else (0.055+0.14*t)) for t in vals]
        widths = (0.06+0.19*vals) if shown.number_of_edges()>30000 else (0.20+0.55*vals)
        lc = LineCollection(segments,colors=rgba,linewidths=widths,zorder=1,rasterized=True)
        ax.add_collection(lc)
    if shown.number_of_nodes():
        nodes = list(shown.nodes())
        strength = dict(shown.degree(weight='weight'))
        top = np.quantile(list(strength.values()), .95) if strength else 1
        sizes = [(1.0+3.5*math.sqrt(min(1,strength[n]/max(top,1)))) if len(nodes)>650 else (8+25*math.sqrt(min(1,strength[n]/max(top,1)))) for n in nodes]
        ax.scatter([layout[n][0] for n in nodes],[layout[n][1] for n in nodes],
                   c=[colors[groups[n]%len(colors)] for n in nodes],s=sizes,
                   edgecolors='none' if len(nodes)>650 else 'white',linewidths=0 if len(nodes)>650 else .28,alpha=.88,zorder=2,rasterized=True)
    ax.margins(.10)
    if include_title:
        fig.suptitle(title, x=.08,y=.965,ha='left',fontsize=13,fontweight='semibold',color='#182B37')
    # Text outside main graph is brief and sized for IEEE column reproduction.
    fig.text(.08,.087,f'{month} UTC  |  {note}  |  {layout_kind} layout',fontsize=8.5,color='#3D5562')
    fig.text(.08,.058,f'Displayed: {shown.number_of_nodes():,} nodes, {shown.number_of_edges():,} edges'
             f'  |  Full contact graph: {full.number_of_nodes():,} nodes, {full.number_of_edges():,} edges',
             fontsize=7.7,color='#506371')
    fig.subplots_adjust(left=.04,right=.96,top=.91,bottom=.12)
    output.parent.mkdir(parents=True,exist_ok=True)
    fig.savefig(output,dpi=dpi,bbox_inches='tight',pad_inches=.07,facecolor='white')
    plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('graph',type=Path,help='Converted temporal contact .txt from build_contact_graph')
    p.add_argument('--month',default='2020-04',help='UTC calendar month YYYY-MM (default 2020-04)')
    p.add_argument('--max-visible-nodes',type=int,default=0,help='Maximum nodes to draw (0 = ALL, default 0)')
    p.add_argument('--output',type=Path,default=None,help='Output .png or .pdf (default graph stem_month_ieee.png)')
    p.add_argument('--seed',type=int,default=42,help='Deterministic layout seed')
    p.add_argument('--dpi',type=int,default=300)
    p.add_argument('--csv',type=Path,help='Optional export of FULL monthly weighted edge list')
    p.add_argument('--no-title',action='store_true',help='Omit plot title for a concise figure')
    a=p.parse_args()
    if not a.graph.is_file():
        p.error(f'Input not found: {a.graph}')
    if a.max_visible_nodes<0 or a.dpi<=0:
        p.error('--max-visible-nodes must be nonnegative; --dpi positive')
    start,end=month_bounds(a.month)
    out=a.output or a.graph.with_name(a.graph.stem+f'_snapshot_{a.month}_ieee.png')
    if out.suffix.lower() not in ('.png','.pdf','.svg'):
        p.error('Output must be PNG, PDF, or SVG')
    full,counts=load_full_graph(a.graph,start,end)
    if not full.number_of_nodes():
        print('WARNING: No non-self contact events found in selected month')
    vis,note=select_visual_nodes(full,a.max_visible_nodes or full.number_of_nodes()+1,a.seed)
    title='Empirical contact network' if a.graph.stem.startswith('2000_NHSN_sequences') else 'Generated contact network'
    plot(full,vis,title,note,a.month,out,a.seed,a.dpi,include_title=not a.no_title)
    report={
        'source':str(a.graph.resolve()),'window_start_utc':start.isoformat(),'window_end_utc':end.isoformat(),
        'full_contact_participating_nodes':full.number_of_nodes(),'full_distinct_contact_pairs':full.number_of_edges(),
        'visual_nodes':vis.number_of_nodes(),'visual_edges':vis.number_of_edges(),
        'visualization_scope':note,'all_contact_participants_and_edges_shown':vis.number_of_nodes()==full.number_of_nodes() and vis.number_of_edges()==full.number_of_edges(),'node_count_caution':'The .txt contact graph alone does not provide the full hospital-presence mask used by network_stats.py.',
        'interval_records':counts['interval_records'],'overlapping_intervals':counts['overlapping_intervals'],
        'self_intervals':counts['self_intervals'],'node_list_entries':counts['header_nodes']}
    report_path=out.with_suffix('.json')
    report_path.write_text(json.dumps(report,indent=2),encoding='utf-8')
    if a.csv:
        a.csv.parent.mkdir(parents=True,exist_ok=True)
        with a.csv.open('w',newline='',encoding='utf-8') as f:
            w=csv.writer(f)
            w.writerow(['node_a','node_b','weight_seconds'])
            for u,v,d in full.edges(data=True):
                w.writerow([u,v,round(d['weight'],4)])
    print(f'Window: [{start.isoformat()}, {end.isoformat()})')
    print(f'Full contact graph: {full.number_of_nodes():,} contact-participating nodes, {full.number_of_edges():,} edges')
    print(f'Displayed graph: {vis.number_of_nodes():,} nodes, {vis.number_of_edges():,} edges')
    print(f'Saved: {out.resolve()}')
    print(f'Metadata: {report_path.resolve()}')
    print('NOTE: isolated hospital-present patients are not recoverable from this .txt-only visualizer; do not compare its node count to network_stats.num_nodes.')

if __name__=='__main__':
    main()
