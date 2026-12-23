"""Single-column SHUFFLE figure. Run with Python 3 + matplotlib.
All contact weights are computed from half-open occupancy intervals.
"""
from itertools import combinations
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Patch, Circle
from matplotlib.lines import Line2D

OUT = Path(__file__).resolve().parent
WIDTH = 3.5 # inches; set to the manuscript's actual column width if needed
COLORS = {'A':'#2C7FB8','B':'#D49D3E','C':'#17A398'}
INK = '#24394A'
# Renumbered clockwise from upper left after horizontal reflection.
ORIGINAL = {'P1':[('B',6,10)], 'P2':[('A',0,5),('B',5,9)],
            'P3':[('A',2,7),('C',7,10)], 'P4':[('B',4,8),('C',8,12)], 'P5':[('C',0,6)]}
NEW_STARTS = dict(zip(ORIGINAL,[4,6,0,2,0]))
WINDOW = (0,15)
SHUFFLED = {p:[(u,s+NEW_STARTS[p]-v[0][1],e+NEW_STARTS[p]-v[0][1]) for u,s,e in v] for p,v in ORIGINAL.items()}
assert sorted(NEW_STARTS.values()) == sorted(v[0][1] for v in ORIGINAL.values())

def contacts(schedule):
    weights = {}
    for p,q in combinations(schedule,2):
        w = sum(max(0,min(e,f,WINDOW[1])-max(s,t,WINDOW[0]))
                for u,s,e in schedule[p] for v,t,f in schedule[q] if u==v)
        if w: weights[p,q] = w
    return weights

plt.rcParams.update({'font.family':'DejaVu Sans','font.size':8,'pdf.fonttype':42,
                     'svg.fonttype':'none','axes.spines.top':False,'axes.spines.right':False,
                     'text.color':INK,'axes.labelcolor':INK,'xtick.color':INK,'ytick.color':INK})

def axes_at(fig,x,y,w,h):
    W,H=fig.get_size_inches()
    return fig.add_axes([x/W,y/H,w/W,h/H])

def timeline(ax,schedule,highlight=False):
    for i,(p,visits) in enumerate(schedule.items()):
        for u,s,e in visits:
            ax.barh(i,e-s,left=s,height=.64,color=COLORS[u],edgecolor='white',linewidth=.4,zorder=3)
            ax.text(4.05 if highlight and p=="P3" and u=="A" else (s+e)/2,i,u,ha='center',va='center',fontsize=7.5,color='white' if u=='A' else '#142C31',fontweight='bold',zorder=4)
    if highlight:
        ax.add_patch(Rectangle((2,.60),3,1.80,fill=False,ls=(0,(3,2)),lw=.65,ec=INK,zorder=5))
        ax.text(3.5,.53,'3 h',ha='center',va='bottom',fontsize=7.5,color=INK)
    ax.set(xlim=WINDOW,ylim=(4.55,-1.0),yticks=range(5),yticklabels=list(schedule),xticks=range(0,16,3))
    ax.grid(axis='x',color='#DFE4E8',lw=.45); ax.set_axisbelow(True)
    ax.spines['left'].set_visible(False); ax.spines['bottom'].set_color('#AAB2BB'); ax.spines['bottom'].set_linewidth(.55)
    ax.tick_params(axis='both',length=0,pad=2.5,labelsize=7.5)

# Shared layout based on the user's sketch. The four main nodes form a
# square; P5 sits halfway up the right side, offset from the square.
POS = {'P1':(0,1), 'P2':(1,1), 'P3':(1,0), 'P4':(0,0), 'P5':(1.72,.5)}
NODE_RADIUS = .135

def graph(ax,schedule):
    ax.set(xlim=(-.23,1.94), ylim=(-.24,1.24))
    ax.set_aspect('equal'); ax.axis('off')
    for (p,q),w in contacts(schedule).items():
        x,y=POS[p]; X,Y=POS[q]
        ax.plot([x,X],[y,Y],color='#64748B',lw=.4+.30*w,
                solid_capstyle='round',zorder=1)
        ax.text((x+X)/2,(y+Y)/2,str(w),ha='center',va='center',
                fontsize=7.5,zorder=2,bbox=dict(fc='white',ec='none',pad=.65))
    for p,(x,y) in POS.items():
        ax.add_patch(Circle((x,y),NODE_RADIUS,fc='#F3F6F8',ec='#334B60',lw=.85,zorder=3))
        ax.text(x,y,p,ha='center',va='center',color=INK,weight='medium',fontsize=7.3,zorder=4)

def make():
    H=3.23
    fig=plt.figure(figsize=(WIDTH,H),facecolor='white')
    fig.legend(handles=[Patch(facecolor=c,label=f'Unit {u}') for u,c in COLORS.items()],
               loc='upper left',bbox_to_anchor=(.045/WIDTH,1-.025/H),ncol=3,frameon=False,
               fontsize=7.5,handlelength=1.15,handleheight=.8,handletextpad=.4,columnspacing=1.1,borderaxespad=0,borderpad=0)
    rows=[ORIGINAL,SHUFFLED]
    for i,schedule in enumerate(rows):
        y=H-1.48-i*1.45
        left=.26; right=1.83; tw=1.45+(WIDTH-3.5)/2
        right+=(WIDTH-3.5)/2
        ax=axes_at(fig,left,y,tw,1.04); timeline(ax,schedule,highlight=i==0)
        g=axes_at(fig,right,y-.035,WIDTH-right-.045,1.12); graph(g,schedule)
        title_y=(y+1.10)/H
        fig.text(.045/WIDTH,title_y,'(a) Original' if i==0 else '(b) Shuffled',fontsize=8,weight='bold',va='bottom')
        if i==len(rows)-1:
            ax.set_xlabel('Time (hours)',fontsize=8,labelpad=2)
    # Midpoint of the clear gap between the top ticks and lower heading.
    fig.add_artist(Line2D([.045/WIDTH,1-.045/WIDTH], [1.575/H]*2,
                          transform=fig.transFigure,color='#D1D5DB',lw=.45,
                          solid_capstyle='butt'))
    stem='shuffle_mirrored'
    for ext in ('pdf','svg','png'):
        fig.savefig(OUT/f'{stem}.{ext}',dpi=600,facecolor='white')
    plt.close(fig)

if __name__=='__main__':
    print('Original:',contacts(ORIGINAL)); print('Shuffled:',contacts(SHUFFLED))
    make()
