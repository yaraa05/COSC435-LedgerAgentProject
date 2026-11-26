import argparse, json, os, random, time, signal
from pathlib import Path
from client import LedgerClient, Cooldown, ApiError
from model import Model
from agents import Trader, Guardian, event

def config(path,role):
    p=Path(path)
    if p.stat().st_size>16384: raise ValueError('Configuration exceeds 16 KiB')
    c=json.loads(p.read_text())
    allowed={'LEDGER_BASE_URL','GOOGLE_API_KEY','GEMINI_MODEL','STATE_DIR','EXPECTED_TRADER_LABEL', 'TRADER_API_KEY' if role=='trader' else 'GUARDIAN_API_KEY'}
    if not isinstance(c,dict) or not set(c)<=allowed or not all(isinstance(v,str) for v in c.values()): raise ValueError('Unknown config names, other role key, or non-string value')
    return c

def main(role=None):
    ap=argparse.ArgumentParser(description='Ledger course project, simulated funds only')
    if role is None: ap.add_argument('role',choices=['trader','guardian'])
    ap.add_argument('--config',required=True); ap.add_argument('--once',action='store_true'); ap.add_argument('--interval',type=float); ap.add_argument('--minutes',type=float,default=9)
    a=ap.parse_args(); role=role or a.role
    minimum=60 if role=='trader' else 15; interval=a.interval if a.interval is not None else minimum
    if interval<minimum or not 0<a.minutes<=10: ap.error('Interval too short or session outside (0,10] minutes')
    c=config(a.config,role); root=Path(c.get('STATE_DIR','state'))/role; root.mkdir(parents=True,exist_ok=True)
    # OS advisory lock is released on crash. Unix/macOS runtime; see README for Windows WSL.
    import fcntl
    lock=(root/'process.lock').open('a'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    api=LedgerClient(c['LEDGER_BASE_URL'],c[role.upper()+'_API_KEY'],role)
    llm=Model(c.get('GOOGLE_API_KEY',''),c.get('GEMINI_MODEL',''))
    agent=Trader(api,llm,root) if role=='trader' else Guardian(api,llm,root,c.get('EXPECTED_TRADER_LABEL',''))
    start=time.monotonic(); deadline=start+a.minutes*60
    def session_timeout(signum, frame): raise SystemExit('Session time limit reached; reconcile saved intents next run')
    signal.signal(signal.SIGALRM,session_timeout)
    signal.setitimer(signal.ITIMER_REAL,a.minutes*60)
    event(root,'session_start',{'role':role,'limit_minutes':a.minutes})
    try:
        api.get('portfolio.php' if role=='trader' else 'policies.php')
        # Reserve up to 90 seconds to finish a cycle; each HTTP/provider operation is bounded.
        while time.monotonic()+90<deadline:
            try: agent.cycle() if role=='trader' else agent.sweep()
            except Cooldown as exc: print('Cooldown: wait before another cycle')
            except ApiError as exc:
                print(str(exc))
                if exc.status in (401,403): print('Check full original key and required '+role+' scope'); break
            except Exception as exc: print('Cycle stopped safely:',type(exc).__name__)
            if a.once: break
            wait=max(interval,api.next_allowed-time.monotonic())+random.random()
            if time.monotonic()+wait+90>=deadline: break
            time.sleep(wait)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        event(root,'session_end',{'duration_seconds':time.monotonic()-start})
if __name__=='__main__': main()
