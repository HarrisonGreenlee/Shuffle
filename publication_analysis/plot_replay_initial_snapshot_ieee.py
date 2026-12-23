
#!/usr/bin/env python3*

r"""Draw the FULL first daily REPLAY temporal-contact snapshot, IEEE paper style.



Default time window: [2020-03-01 00:00 UTC, 2020-03-02 00:00 UTC),

matching the FINAL REPLAY command's --start-time 1583020800 and

--static-network-duration 86400. REPLAY disease-state step is separately

--step-size 14400 (4 hours). This is a daily AGGREGATE of contacts, not a

frozen instantaneous census and not a diagram of epidemic transmission.



Only the converted temporal contact graph .txt is read. Consequently, all

CONTACT-PARTICIPATING patients and ALL edges are included, but patients

present in the hospital without a recorded contact are not recoverable from

this file alone (the statistics DLL uses additional presence information).



Usage from Windows PowerShell, within shuffle_git:

  py .\plot_replay_initial_snapshot_ieee.py \`

    '.\NHSN_unit_dataset\2000_NHSN_sequences.txt' \`

    --output '.\NHSN_unit_dataset\generated\replay_initial_contact_snapshot.pdf'



Dependencies: pip install networkx matplotlib numpy



Produces the figure plus a sidecar .json with graph counts and provenance.

"""

from __future__ import annotations



import argparse

import json

import math

from collections import defaultdict

from datetime import datetime, timedelta, timezone

from pathlib import Path



REPLAY_START_UNIX = 1583020800

REPLAY_STATIC_SECONDS = 86400

REPLAY_STEP_SECONDS = 14400

PALETTE = ['#1687AE', '#C87943', '#8067B5', '#2D9F8C', '#CB6482',

           '#6B93BC', '#9C982E', '#AC6F98', '#64805B', '#BD8A50',

           '#5B91A1', '#AC7690', '#7C8D5C', '#D19373']





def load_contact_network(path: Path, start: float, end: float):

    """Sum the clipped durations per undirected pair from the converted edge file."""

    import networkx as nx

    weights = defaultdict(float)

    nrows = nwin = nself = 0

    declared_nodes = 0

    with path.open(encoding='utf-8-sig', errors='replace') as stream:

        for lineno, raw in enumerate(stream, 1):

            line = raw.strip()

            if not line or line.startswith('#'):

                continue

            if line.startswith('NODE_LIST'):

                declared_nodes = len(line.split()) - 1

                continue

            nrows += 1

            fields = [x.strip() for x in line.rstrip(';').split(',')]

            if len(fields) != 4:

                raise ValueError(f'{path}:{lineno}: expected u,v,start,end; found {len(fields)} fields')

            u, v = int(fields[0]), int(fields[1])

            left = datetime.fromisoformat(fields[2].replace('Z', '+00:00')).timestamp()

            right = datetime.fromisoformat(fields[3].replace('Z', '+00:00')).timestamp()

            dt = min(right, end) - max(left, start)

            if dt <= 0:

                continue

            if u == v:

                nself += 1

                continue

            nwin += 1

            weights[(min(u, v), max(u, v))] += dt

    graph = nx.Graph()

    graph.add_weighted_edges_from((u, v, w) for (u, v), w in weights.items())

    return graph, dict(raw_edge_records=nrows, overlapping_contact_intervals=nwin,

                       overlapping_self_intervals=nself, header_node_count=declared_nodes)





def detect_communities(graph, seed: int, resolution: float):

    import networkx as nx

    if graph.number_of_nodes() == 0:

        return []

    if graph.number_of_edges() == 0:

        return [set(graph.nodes())]

    # Use the unweighted topology for community labels, never hospital units.*

    # Louvain is substantially faster than greedy modularity for dense snapshots.*

    try:

        parts = nx.community.louvain_communities(

            graph, weight=None, resolution=resolution, seed=seed)

    except AttributeError:

        parts = list(nx.community.asyn_lpa_communities(graph, weight=None, seed=seed))

    return sorted((set(p) for p in parts), key=lambda p: (-len(p), min(p)))





def spaced_layout(graph, parts, seed: int, separation: float, layout_aspect: float = 1.7,
                  layout_iterations: int = 550):
    """Topology-aware, collision-free COMMUNITY layout for a wide page.

    A weighted metagraph represents each Louvain community as a single disk.
    NetworkX spring forces arrange the COMMUNITY centers according to actual
    cross-community contacts. A deterministic collision-relaxation step keeps
    circular communities separated. Within each community, an independent
    isotropic spring layout preserves node geometry. No x-stretch is applied
    to node coordinates or edges.
    """
    import networkx as nx
    import numpy as np

    positions, membership = {}, {}
    if not parts:
        return positions, membership, []

    k = len(parts)
    radii = np.array([max(.8, math.sqrt(len(c)) * .21) for c in parts], dtype=float)
    node_to_community = {n: ci for ci, c in enumerate(parts) for n in c}

    meta = nx.Graph()
    meta.add_nodes_from(range(k))
    for u, v in graph.edges():
        i, j = node_to_community[u], node_to_community[v]
        if i != j:
            a, b = sorted((i, j))
            if meta.has_edge(a, b):
                meta[a][b]['contacts'] += 1
            else:
                meta.add_edge(a, b, contacts=1)
    for _, _, d in meta.edges(data=True):
        # Log weighting prevents a single very dense connection dominating.
        d['spring_weight'] = 1.0 + math.log1p(d['contacts'])

    if k == 1:
        centers = np.zeros((1, 2), dtype=float)
    else:
        # Real force-directed positions of connected communities (not individual
        # patient nodes). The desired aspect shapes the canvas available to the
        # gravity targets; the disks themselves remain circular.
        raw = nx.spring_layout(meta, seed=seed, weight='spring_weight',
                               iterations=350, scale=1.0)
        targets = np.array([raw[i] for i in range(k)], dtype=float)
        targets -= targets.mean(axis=0)
        targets[:, 0] *= layout_aspect
        extent = np.ptp(targets, axis=0)
        norm = max(float(np.max(extent)), 1.e-9)
        # Area-based scale ensures the centers have room to separate.
        typical = math.sqrt(float(np.sum(radii**2)))
        targets *= (2.9 * typical / norm)
        centers = targets.copy()
        mass = np.sqrt(np.array([len(p) for p in parts], dtype=float))

        # Repulsion of *community disks*, with gentle attraction to the
        # spring layout. This adjusts their positions, not their shapes.
        for iteration in range(layout_iterations):
            pull = .055 if iteration < layout_iterations * .8 else .015
            centers += pull * (targets - centers)
            shifts = np.zeros_like(centers)
            max_overlap = 0.0
            for i in range(k):
                for j in range(i + 1, k):
                    delta = centers[j] - centers[i]
                    dist = float(np.linalg.norm(delta))
                    required = separation * (radii[i] + radii[j])
                    overlap = required - dist
                    if overlap <= 0:
                        continue
                    max_overlap = max(max_overlap, overlap)
                    if dist < 1e-9:
                        angle = (i * 71 + j * 137 + seed) * 2.39996322973
                        direction = np.array([math.cos(angle), math.sin(angle)])
                    else:
                        direction = delta / dist
                    # Larger communities move less than smaller ones.
                    wi = mass[j] / (mass[i] + mass[j])
                    wj = mass[i] / (mass[i] + mass[j])
                    shifts[i] -= direction * overlap * wi * .65
                    shifts[j] += direction * overlap * wj * .65
            centers += shifts
            if max_overlap < .002 and iteration > 50:
                break

        # Remove any tiny residual overlap without altering shape/size.
        for _ in range(500):
            corrected = False
            for i in range(k):
                for j in range(i + 1, k):
                    delta = centers[j] - centers[i]
                    dist = float(np.linalg.norm(delta))
                    gap = separation * (radii[i] + radii[j]) - dist
                    if gap <= 1.e-5:
                        continue
                    corrected = True
                    direction = delta / dist if dist > 1e-9 else np.array([1., 0.])
                    centers[i] -= .5 * gap * direction
                    centers[j] += .5 * gap * direction
            if not corrected:
                break
        centers -= centers.mean(axis=0)

    discs = [(float(c[0]), float(c[1]), float(r))
             for c, r in zip(centers, radii)]
    for ci, nodes in enumerate(parts):
        cx, cy = centers[ci]
        rad = radii[ci]
        node_list = sorted(nodes)
        if len(node_list) == 1:
            positions[node_list[0]] = (float(cx), float(cy))
        elif len(node_list) > 2500:
            ga = math.pi * (3 - math.sqrt(5))
            for rank, node in enumerate(node_list):
                angle = rank * ga
                rho = .91 * rad * math.sqrt((rank + .5) / len(node_list))
                positions[node] = (float(cx + rho * math.cos(angle)),
                                   float(cy + rho * math.sin(angle)))
        else:
            sub = graph.subgraph(node_list)
            local = nx.spring_layout(sub, seed=seed + ci, weight=None,
                                     iterations=110 if len(nodes) <= 650 else 65,
                                     k=1.9 / math.sqrt(len(nodes)), scale=1.)
            pts = np.array([local[n] for n in node_list], dtype=float)
            pts -= pts.mean(axis=0)
            lengths = np.linalg.norm(pts, axis=1)
            radius = max(float(np.quantile(lengths, .995)), 1.e-8)
            pts *= (rad * .96 / radius)
            norms = np.linalg.norm(pts, axis=1)
            pts *= np.minimum(1., rad * .97 / np.maximum(norms, 1.e-8))[:, None]
            for node, xy in zip(node_list, pts):
                positions[node] = (float(cx + xy[0]), float(cy + xy[1]))
        membership.update({node: ci for node in nodes})
    return positions, membership, discs



def render(graph, outfile: Path, start_dt, end_dt, seed, separation, resolution,

           dpi, page, edge_opacity, show_footer, layout_aspect, layout_iterations, outer_pad):

    import numpy as np

    import networkx as nx

    import matplotlib

    matplotlib.use('Agg')

    import matplotlib.pyplot as plt

    from matplotlib.collections import LineCollection



    parts = detect_communities(graph, seed, resolution)

    print(f'Community detection: {len(parts)} groups; largest sizes {[len(p) for p in parts[:12]]}', flush=True)

    layout, membership, centers = spaced_layout(graph, parts, seed, separation, layout_aspect, layout_iterations)



    # Wide full-width IEEE figure with equal X/Y scale; no geometric stretching.
    # A nearly full canvas axes + small footer band minimizes dead space.
    figsize = (8.6, 6.3) if page == 'portrait' else (11.2, 6.1)
    fig = plt.figure(figsize=figsize, facecolor='white')
    ax = fig.add_axes([.012, .060 if show_footer else .012, .976,
                       .916 if show_footer else .976])

    ax.set_aspect('equal', adjustable='box')

    ax.set_axis_off()

    ax.set_facecolor('white')



    n = graph.number_of_nodes()

    m = graph.number_of_edges()

    if m:

        edge_records = list(graph.edges(data=True))

        durations = np.asarray([d['weight'] for _, _, d in edge_records], dtype=float)

        # All lines visible but faint: reduce the usual dense hairball effect.*

        v = np.log1p(durations)

        lo, hi = np.quantile(v, [.15, .95])

        norm = np.clip((v-lo) / max(hi-lo, 1e-8), 0, 1)

        intra = np.asarray([membership[u] == membership[vv] for u,vv,_ in edge_records])

        # Neutral ink emphasizes structural patterns without implying spatial distance.*

        rgba = np.zeros((m,4), dtype=float)

        rgba[:,:3] = np.array([.33,.42,.48])

        rgba[:,3] = np.where(intra, edge_opacity*(.55+.45*norm),

                             edge_opacity*(.30+.35*norm))

        width = .09 + .20*norm

        segments = np.array([[layout[u],layout[vv]] for u,vv,_ in edge_records], dtype=np.float32)

        edges_artist = LineCollection(segments, colors=rgba, linewidths=width,

                                      zorder=1, rasterized=True)

        ax.add_collection(edges_artist)



    if n:

        nodes = sorted(graph.nodes())

        node_sizes = 10.0 if n < 1500 else 5.7 if n < 3500 else 3.3

        ax.scatter([layout[x][0] for x in nodes], [layout[x][1] for x in nodes],

                   c=[PALETTE[membership[x] % len(PALETTE)] for x in nodes],

                   s=node_sizes, alpha=.96, edgecolors='white', linewidths=.12,

                   zorder=3, rasterized=True)

        coords = np.array(list(layout.values()), dtype=float)

        xmin, ymin = coords.min(axis=0)

        xmax, ymax = coords.max(axis=0)

        # Center and preserve equal scaling with small margins.*

        dx = max(xmax - xmin, 1e-8)
        dy = max(ymax - ymin, 1e-8)
        ax.set_xlim(xmin - outer_pad * dx, xmax + outer_pad * dx)
        ax.set_ylim(ymin - outer_pad * dy, ymax + outer_pad * dy)

    else:

        ax.text(.5,.5,'No contact-participating patients in this window',

                transform=ax.transAxes,ha='center',va='center',fontsize=10)



    if show_footer:

        fig.text(.5,.023,

                 f'{start_dt:%b %d, %Y}  |  {int((end_dt-start_dt).total_seconds()/3600)}-hour UTC aggregation  |  '

                 f'{n:,} contact-participating patients  |  {m:,} unique edges',

                 ha='center', va='center',fontsize=8,color='#3B5360')

    outfile.parent.mkdir(parents=True, exist_ok=True)

    fig.savefig(outfile, dpi=dpi, facecolor='white', bbox_inches='tight', pad_inches=.015)

    plt.close(fig)

    return { 'communities':len(parts), 'community_sizes':[len(x) for x in parts],

             'layout':'spring-connected-community-centers-with-collision-relaxation',
             'separation':separation, 'layout_aspect':layout_aspect,
             'layout_iterations':layout_iterations, 'outer_pad':outer_pad,

             'node_colors':'algorithmically detected communities; not hospital units',

             'edge_draw':'all edges, duration-modulated opacity, edge layer rasterized'}





def main(argv=None):

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    p.add_argument('graph', type=Path, help='Converted temporal contact .txt (empirical or synthetic)')

    p.add_argument('--output', type=Path, default=Path('replay_initial_daily_contact_network.pdf'))

    p.add_argument('--start-unix', type=int, default=REPLAY_START_UNIX,

                   help='UTC start timestamp (default final REPLAY start 1583020800)')

    p.add_argument('--window-seconds', type=int, default=REPLAY_STATIC_SECONDS,

                   help='Contact aggregation window (default 86400 = one day)')

    p.add_argument('--separation', type=float, default=1.28,

                   help='Gap between community discs (increase to spread clusters apart; default 1.28)')

    p.add_argument('--layout-aspect', type=float, default=1.7,
                   help='Target wider community-center force layout, without stretching nodes (default=1.7)')
    p.add_argument('--layout-iterations', type=int, default=550,
                   help='Community collision and spring-relaxation iterations (default=550)')
    p.add_argument('--outer-pad', type=float, default=.035,
                   help='Fractional outer margin on each data axis (default=.035)')
    p.add_argument('--resolution', type=float, default=1.10,

                   help='Louvain detection resolution (default 1.10)')

    p.add_argument('--edge-opacity', type=float, default=.10,

                   help='Maximum base opacity per edge (default 0.10)')

    p.add_argument('--page', choices=('portrait','landscape'),default='landscape',
                   help='Wide full-width journal graphic; landscape is extra-wide')

    p.add_argument('--seed', type=int, default=42)

    p.add_argument('--dpi', type=int, default=350)

    p.add_argument('--no-footer', action='store_true',
                   help='Omit image footer (recommended if the LaTeX caption already states all counts)')

    a=p.parse_args(argv)

    if not a.graph.is_file():

        p.error(f'Cannot find converted contact graph: {a.graph}')

    if not (0 < a.window_seconds <= 31*86400 and a.separation >= 1.0

            and a.resolution > 0 and a.dpi > 0 and 0 < a.edge_opacity <= .5
             and 0.8 <= a.layout_aspect <= 4.0 and 50 <= a.layout_iterations <= 3000
             and 0 <= a.outer_pad <= .25):

        p.error('Invalid window, layout, dpi, or opacity setting')

    if a.output.suffix.lower() not in ('.png','.pdf','.svg'):

        p.error('Output must be .png, .pdf, or .svg')

    begin = datetime.fromtimestamp(a.start_unix, timezone.utc)

    end = begin + timedelta(seconds=a.window_seconds)

    print(f'Graph window: [{begin.isoformat()}, {end.isoformat()})',flush=True)

    graph, parse_info=load_contact_network(a.graph,a.start_unix,a.start_unix+a.window_seconds)

    print(f'Full contact graph: {graph.number_of_nodes():,} contact-participating patients, '

          f'{graph.number_of_edges():,} edges',flush=True)

    metadata=render(graph,a.output,begin,end,a.seed,a.separation,a.resolution,

                    a.dpi,a.page,a.edge_opacity,not a.no_footer,
                    a.layout_aspect,a.layout_iterations,a.outer_pad)

    metadata.update({'source_graph':str(a.graph.resolve()),

                     'contact_window_start_utc':begin.isoformat(),

                     'contact_window_end_utc':end.isoformat(),

                     'epidemic_step_seconds':REPLAY_STEP_SECONDS,

                     'static_network_duration_seconds':REPLAY_STATIC_SECONDS,

                     'graph_contact_participating_nodes':graph.number_of_nodes(),

                     'graph_unique_undirected_edges':graph.number_of_edges(),

                     'total_undirected_weight_seconds':round(sum(d['weight'] for _,_,d in graph.edges(data=True)),2),

                     'scope_note':'All contact-participating patients and edges shown; hospital-present isolates cannot be recovered from the converted .txt alone.',

                     'window_note':'Daily aggregated contact snapshot; NOT an instantaneous contact graph or an individual four-hour epidemic step.',

                     **parse_info})

    report=a.output.with_suffix('.json')

    report.write_text(json.dumps(metadata,indent=2),encoding='utf-8')

    print(f'Saved: {a.output.resolve()}\nMetadata: {report.resolve()}',flush=True)

    print('NOTE: Hospital-present isolated patients absent from converted contact file are not included.',flush=True)

    return 0



if __name__=='__main__':

    raise SystemExit(main())





# py .\plot_replay_initial_snapshot_ieee.py \`*

#   ".\NHSN_unit_dataset\2000_NHSN_sequences.txt" \`*

#   --output ".\NHSN_unit_dataset\generated\replay_initial_daily_contact_network.png" \`*

#   --separation 1.5 \`*

#   --dpi 350*
