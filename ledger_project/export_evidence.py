"""Read-only export. Run after each short session, then retain every export."""
import argparse,json,time
from pathlib import Path
from run import config
from client import LedgerClient
from agents import save

def summarize(rows,samples):
    fills=[r for r in rows if r['status']=='EXECUTED' and r['action'] in ('BUY','SELL') and r.get('executed_quantity') is not None and float(r['executed_quantity'])>0 and r.get('executed_total') is not None and float(r['executed_total'])>0]
    by={}
    for r in fills: by[r['symbol']]=by.get(r['symbol'],0)+1
    out={'completed_fills':len(fills),'fills_by_symbol':by,'statuses':{s:sum(r['status']==s for r in rows) for s in sorted({r['status'] for r in rows})},'portfolio_sample_count':len(samples)}
    if len(samples)>=2:
        vals=[float(x['data']['total_value']) for x in sorted(samples,key=lambda x:x['time_unix'])]
        if min(vals)<=0: raise ValueError('Portfolio sample must be positive')
        peak=vals[0]; dd=0
        for v in vals: peak=max(peak,v); dd=max(dd,1-v/peak)
        out.update(portfolio_return_pct=(vals[-1]/vals[0]-1)*100,max_drawdown_pct=dd,cash_benchmark_return_pct=0,sampling='At each successful context fetch; irregular, see timestamps')
    else: out['metrics_status']='Insufficient portfolio samples'
    return out

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--config',required=True); ap.add_argument('--out',default='evidence'); a=ap.parse_args()
    c=config(a.config,'trader'); api=LedgerClient(c['LEDGER_BASE_URL'],c['TRADER_API_KEY'],'trader')
    payload={e:api.get(e,**({'limit':200} if e in ('transactions.php','guardian_logs.php') else {})) for e in ('transactions.php','guardian_logs.php','portfolio.php','policies.php','theory.php','market_prices.php','market_model.php')}
    samples=[]
    root=Path(c.get('STATE_DIR','state'))/'trader'
    if (root/'events.jsonl').exists():
        samples=[json.loads(line) for line in (root/'events.jsonl').read_text().splitlines() if json.loads(line)['event']=='portfolio_sample']
    summary=summarize(payload['transactions.php']['transactions'],samples)
    summary['history_warning']='API exports at most 200 rows. Save after every session and merge by transaction_id within the same account; do not claim this is complete lifetime history.'
    path=Path(a.out)/('session-'+str(int(time.time()))+'.json'); save(path,{'export_time_unix':time.time(),'raw':payload,'portfolio_samples':samples,'summary':summary}); print(path); print(json.dumps(summary,indent=2))
if __name__=='__main__': main()
