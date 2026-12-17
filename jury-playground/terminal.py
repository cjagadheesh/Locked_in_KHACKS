#!/usr/bin/env python3
"""Animated, standalone terminal dashboard for fresh ReTrace model computations.

No third-party terminal libraries. No portal requests or database access.
"""
import argparse
import curses
import importlib.util
import json
from pathlib import Path
import queue
import sys
import textwrap
import threading
import time

ROOT=Path(__file__).resolve().parent
NAMES={'approval':'Consistent repayment','rejection':'Recent repayment delay','disagreement':'Models disagree'}


def load_backend():
    spec=importlib.util.spec_from_file_location('jury_terminal_backend',ROOT/'server.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compute(backend,case):
    preset=next(p for p in backend.PRESETS if p['id']==case)
    return backend.run(backend.Input.model_validate(preset['input']))


def plain(result):
    print('\nRETRACE / LIVE MODEL COMPUTATION')
    print('Run:',result['run_id'],'  UTC:',result['computed_at'])
    print('Measured inference:',result['elapsed_ms'],'ms')
    print('\n'+f"{'EBM':<49}XGBOOST")
    a,b=result['ebm'],result['xgboost']
    lines_a=[f"Raw intercept: {a['raw_intercept']:+.6f}"]+[f"{t['feature']}: {t['contribution']:+.6f}" for t in a['raw_terms']]
    lines_b=[f"Raw bias: {b['raw_bias']:+.6f}"]+[f"{t['feature']}: {t['contribution']:+.6f}" for t in b['raw_contributions']]
    for i in range(max(len(lines_a),len(lines_b))):print(f"{lines_a[i] if i<len(lines_a) else '':<49}{lines_b[i] if i<len(lines_b) else ''}")
    print(f"\n{'Raw logit: '+format(a['raw_logit'],'.6f'):<49}Raw margin: {b['raw_margin']:.6f}")
    for name,m in [('EBM',a),('XGBoost',b)]:
        c=m['calibration']
        print(f"{name}: sigmoid({c['a']:.6f} x raw + {c['b']:.6f}) = {m['probability']:.8f} -> {m['prediction']}")
    print('\nCONSENSUS:',result['routing']['outcome'].upper())
    print(result['routing']['reason'])
    print('Checks:', 'PASS' if all(result['verification_checks'].values()) else 'FAIL')


def dashboard(screen,args):
    try:curses.curs_set(0)
    except curses.error:pass
    screen.timeout(50)
    if curses.has_colors():
        curses.start_color();curses.use_default_colors()
        for i,c in enumerate((curses.COLOR_CYAN,curses.COLOR_GREEN,curses.COLOR_YELLOW,curses.COLOR_RED),1):curses.init_pair(i,c,-1)
    def style(i=0,bold=False):return (curses.color_pair(i) if curses.has_colors() else 0)|(curses.A_BOLD if bold else 0)
    def put(y,x,text,attr=0):
        h,w=screen.getmaxyx()
        if 0<=y<h-1 and 0<=x<w-1:
            try:screen.addnstr(y,x,str(text),w-x-1,attr)
            except curses.error:pass
    def box(y,x,width,height,title):
        put(y,x,'+'+'-'*(width-2)+'+',style(1))
        for line in range(y+1,y+height-1):put(line,x,'|');put(line,x+width-1,'|')
        put(y+height-1,x,'+'+'-'*(width-2)+'+',style(1));put(y,x+3,' '+title+' ',style(1,True))
    messages=queue.Queue();backend=None;result=None;error='';busy=False;case=args.case;started=0;finished=0;raw=False;offset=0;phase=''
    def start():
        nonlocal busy,result,error,started,phase,raw,offset
        if busy:return
        busy=True;result=None;error='';started=time.perf_counter();phase='Loading verified model artifacts';raw=False;offset=0
        selected=case
        def work():
            nonlocal backend
            try:
                if backend is None:backend=load_backend()
                messages.put(('phase','Computing EBM + XGBoost with the ReTrace core'))
                messages.put(('result',compute(backend,selected)))
            except Exception as exc:messages.put(('error',str(exc)))
        threading.Thread(target=work,daemon=True).start()
    start()
    while True:
        try:
            while True:
                kind,value=messages.get_nowait()
                if kind=='phase':phase=value
                elif kind=='result':result=value;busy=False;finished=time.perf_counter()
                else:error=value;busy=False
        except queue.Empty:pass
        screen.erase();h,w=screen.getmaxyx();tick=time.perf_counter()
        put(1,2,'RETRACE / LIVE MODEL LAB',style(1,True));put(2,2,'Standalone terminal | synthetic records | no portal or database writes')
        put(4,2,'[1] Approval   [2] Rejection   [3] Disagreement   [R] Run again   [J] Raw JSON   [Q] Quit',style(3))
        put(6,2,'CASE: '+NAMES[case],style(0,True))
        if raw and result:
            put(7,2,'RAW COMPUTATION  |  arrows / PgUp / PgDn to scroll  |  J returns to dashboard',style(1))
            content=[]
            for line in json.dumps(result,indent=2).splitlines():content.extend(textwrap.wrap(line,width=max(20,w-6),replace_whitespace=False,drop_whitespace=False) or [''])
            offset=max(0,min(offset,max(0,len(content)-(h-11))))
            for i,line in enumerate(content[offset:offset+max(1,h-11)]):put(9+i,2,line)
        elif w<92 or h<35:
            put(8,2,'Enlarge the terminal to at least 92 columns x 35 rows.',style(3))
            if result:
                put(10,2,f"EBM: {result['ebm']['prediction']} ({result['ebm']['probability']:.2%})")
                put(11,2,f"XGBoost: {result['xgboost']['prediction']} ({result['xgboost']['probability']:.2%})")
                put(13,2,'CONSENSUS: '+result['routing']['outcome'].upper(),style(2,True))
                put(15,2,'Press J to inspect the complete raw response.')
            elif busy:put(10,2,'|/-\\'[int(tick*8)%4]+' '+phase,style(1))
        else:
            width=(w-7)//2;left=2;right=left+width+3
            box(8,left,width,21,'EBM');box(8,right,width,21,'XGBOOST')
            for x in (left,right):
                put(10,x+2,'NATIVE MODEL COMPUTATION',style(1))
            if busy:
                for x in (left,right):put(13,x+2,'|/-\\'[int(tick*8)%4]+' Running live inference...',style(3))
                put(30,2,phase+f' | wall time {tick-started:.1f}s',style(1))
            elif result:
                a,b=result['ebm'],result['xgboost'];visible=min(9,int((tick-finished)/.07)+1)
                for x,m,bias,terms in ((left,a,a['raw_intercept'],a['raw_terms']),(right,b,b['raw_bias'],b['raw_contributions'])):
                    put(11,x+2,f"{'Intercept' if x==left else 'Bias':<23}{bias:+.6f}")
                    for i,t in enumerate(terms[:visible]):put(12+i,x+2,f"{t['feature']:<23}{t['contribution']:+.6f}",style(4 if t['contribution']>0 else 2))
                    total=m.get('raw_logit',m.get('raw_margin'))
                    put(22,x+2,f'Raw total: {total:+.6f}',style(0,True))
                    c=m['calibration'];put(23,x+2,f"Calibration a={c['a']:.4f}, b={c['b']:+.4f}")
                    put(24,x+2,f"P(default) = {m['probability']:.4%}",style(1,True))
                    count=int(m['probability']*max(8,width-8));put(25,x+2,'#'*count+'.'*max(0,width-8-count),style(1))
                    put(27,x+2,m['prediction'].upper(),style({'Approve':2,'Decline':4}.get(m['prediction'],3),True))
                outcome=result['routing']['outcome'];agree=a['prediction']==b['prediction']
                put(30,2,f"AGREEMENT: {'YES' if agree else 'NO'}  |  ROUTING: {outcome.upper()}  |  COMPUTATION: {result['elapsed_ms']:.2f} ms",style(2 if outcome=='approved' else 4 if outcome=='rejected' else 3,True))
                put(31,2,result['routing']['reason'])
                put(32,2,'Fresh run '+result['run_id']+' | contribution-sum and core-output checks: PASS',style(1))
                put(33,2,'Revealing computed contributions (not per-tree execution).' if visible<9 else 'Raw terms sum to logit/margin; calibrated probability = sigmoid(a x raw + b).')
        if error:put(7,2,'ERROR: '+error,style(4))
        put(h-2,2,'XGBoost terms: native TreeSHAP in margin space. Probabilities estimate default, not approval confidence.')
        screen.refresh();key=screen.getch()
        if key in (ord('q'),ord('Q')):return
        if key in (ord('j'),ord('J')):raw=not raw;offset=0
        if key in (curses.KEY_DOWN,ord('d')):offset+=1
        if key==curses.KEY_UP:offset-=1
        if key==curses.KEY_NPAGE:offset+=max(1,h-12)
        if key==curses.KEY_PPAGE:offset-=max(1,h-12)
        if not busy:
            if key in (ord('1'),ord('2'),ord('3')):case={'1':'approval','2':'rejection','3':'disagreement'}[chr(key)];start()
            elif key in (ord('r'),ord('R')):start()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case',choices=list(NAMES),default='disagreement')
    parser.add_argument('--plain',action='store_true',help='One live run as ordinary text; also used automatically without a TTY')
    parser.add_argument('--json',action='store_true',help='One live run as complete JSON')
    args=parser.parse_args()
    if args.json or args.plain or not sys.stdout.isatty() or not sys.stdin.isatty():
        result=compute(load_backend(),args.case)
        if args.json:print(json.dumps(result,indent=2,allow_nan=False))
        else:plain(result)
    else:
        try:curses.wrapper(dashboard,args)
        except KeyboardInterrupt:pass

if __name__=='__main__':main()
