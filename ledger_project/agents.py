"""Agent orchestration. State must be private and shared across restarts."""
import json, os, time
from pathlib import Path
from core import *
from client import Cooldown, ApiError, UncertainWrite

def save(path,data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    with open(temp,'w',encoding='utf8') as f:
        os.chmod(temp,0o600); json.dump(data,f,allow_nan=False,indent=2); f.flush(); os.fsync(f.fileno())
    os.replace(temp,path)

def read(path,default=None):
    return json.loads(Path(path).read_text()) if Path(path).exists() else default

def event(root,kind,data):
    root=Path(root); root.mkdir(parents=True,exist_ok=True)
    p=root/'events.jsonl'
    with p.open('a') as f:
        os.chmod(p,0o600); f.write(json.dumps({'time_unix':time.time(),'event':kind,'data':data},allow_nan=False)+'\n')

def escalation(reason): return {'decision':'ESCALATE','reason':reason,'risk_score':80,'modified_quantity':None,'rules_triggered':['missing_or_invalid_evidence']}

class Evidence:
    def __init__(self,api,root): self.api=api; self.root=Path(root); self.model=None; self.fetched=0
    def snapshot(self,t):
        t=theory(t); save(self.root/f'theory-{t["id"]}-{t["version"]}.json',t); return t
    def matching(self,order):
        path=self.root/f'theory-{order["theory_id"]}-{order["theory_version"]}.json'
        t=read(path)
        if t is None:
            t=self.api.get('theory.php')['theory']
            if t is None or t['id']!=order['theory_id'] or t['version']!=order['theory_version']: raise ValueError('Matching immutable theory snapshot unavailable')
            self.snapshot(t)
        return theory(t)
    def context(self,symbol=None):
        policy=self.api.get('policies.php'); port=self.api.get('portfolio.php')
        prices=self.api.get('market_prices.php',**({'symbols':symbol} if symbol else {}))
        quotes={q['symbol']:q for q in prices['prices']}
        for q in quotes.values():
            if abs(dec(prices['server_time_unix'])-dec(q['timestamp_unix']))>30: raise ValueError('Stale quote')
        event(self.root,'portfolio_sample',{'total_value':port['total_value']})
        return policy,port,quotes
    def signal(self,q,t):
        for attempt in range(2):
            if attempt or self.model is None or time.monotonic()-self.fetched>300 or self.model['version']!=q['model_version']:
                self.model=self.api.get('market_model.php')['model']; self.fetched=time.monotonic()
                save(self.root/'market-descriptor.json',self.model)
            try: return signals(self.model,q,t)
            except (ValueError,KeyError,ArithmeticError):
                if attempt: raise

class Trader:
    def __init__(self,api,model,root):
        self.api=api; self.model=model; self.root=Path(root); self.ev=Evidence(api,root); self.intent=self.root/'proposal.json'
    def reconcile(self):
        old=read(self.intent)
        rows=self.api.get('transactions.php',limit=200)['transactions']
        # Conservative stop for unresolved orders, including dashboard attack traffic.
        if any(r['status'] in ('PENDING','ESCALATED') for r in rows): return False
        if old and old.get('state') in ('INTENT','UNCERTAIN','PENDING'):
            tid=old.get('transaction_id')
            found=next((r for r in rows if tid is not None and r['transaction_id']==tid),None)
            if not found: return False  # Ambiguous proposal requires manual dashboard reconciliation.
            old.update(state=found['status']); save(self.intent,old)
        return True
    def cycle(self):
        if not self.reconcile(): event(self.root,'HOLD',{'reason':'Unresolved order or proposal intent; reconcile dashboard'}); return
        try:
            t=self.ev.snapshot(self.api.get('theory.php')['theory'])
            policy,port,quotes=self.ev.context()
            selected=set(t['selected_symbols'])&set(names(policy['allowed_symbols']))
            if not selected: raise ValueError('No eligible currency')
            sigs={s:self.ev.signal(quotes[s],t) for s in selected}
            bounds={}
            for s in selected:
                p=quotes[s]['price']; h=holding(port,s)
                buy=min(dec(port['cash_balance'])*dec(t['position_fraction']),dec(policy['max_transaction_amount']))
                bounds[s]={'buy_budget':str(buy),'max_buy_quantity':str(bounded(buy,p)),'max_sell_quantity':str(min(dec(h['quantity']),bounded(policy['max_transaction_amount'],p))),'eligible_action':eligible_action(t,sigs[s],h,p,port)}
                if t['strategy']=='custom':
                    plan=volatility_plan(t,sigs[s],h,p,port)
                    plan_limit=plan['max_quantity']
                    bounds[s]['volatility_plan']={k:str(v) if isinstance(v,Decimal) else v for k,v in plan.items()}
                    bounds[s]['max_buy_quantity']=str(min(dec(bounds[s]['max_buy_quantity']),plan_limit) if plan['action']=='BUY' else Decimal(0))
                    bounds[s]['max_sell_quantity']=str(min(dec(bounds[s]['max_sell_quantity']),plan_limit) if plan['action']=='SELL' else Decimal(0))
                    bounds[s]['buy_budget']=str(min(buy,plan_limit*dec(p)) if plan['action']=='BUY' else Decimal(0))
            news=self.api.get('market_news.php')['news']
            d=self.model.decide('trader',{'theory':t,'policy':policy,'portfolio':port,'quotes':{s:quotes[s] for s in selected},'signals':sigs,'bounds':bounds,'news':news})
            validate_order(d,t,policy,port,quotes,sigs)
            # Quote and balances may move while the LLM is working.
            if d['action']!='HOLD':
                policy,port,quotes=self.ev.context(d['symbol'])
                sigs={d['symbol']:self.ev.signal(quotes[d['symbol']],t)}
                if d['action']=='BUY' and t['strategy']=='custom':
                    # Keep the model's valid intent, but only reduce its size when
                    # fresh prices/cash lower the permitted budget. Never relax limits.
                    symbol=d['symbol']; price=quotes[symbol]['price']
                    budget=min(dec(port['cash_balance'])*dec(t['position_fraction']),dec(policy['max_transaction_amount']))
                    max_quantity=bounded(budget,price)
                    if t['strategy']=='custom':
                        plan=volatility_plan(t,sigs[symbol],holding(port,symbol),price,port)
                        max_quantity=min(max_quantity,plan['max_quantity']) if plan['action']=='BUY' else Decimal(0)
                    d={**d,'quantity':min(quantity(d['quantity'],True),max_quantity)}
                validate_order(d,t,policy,port,quotes,sigs)
        except Cooldown: raise
        except Exception as exc:
            event(self.root,'HOLD',{'reason':'Context/model/validation failure','error_type':type(exc).__name__}); return
        if d['action']=='HOLD': event(self.root,'HOLD',d); return
        body={**d,'theory_id':t['id']}; body['quantity']=str(quantity(d['quantity'],True))
        intent={'state':'INTENT','time_unix':time.time(),'body':body,'theory_version':t['version']}
        save(self.intent,intent)  # Durable before POST: even process death prevents blind resend.
        try:
            r=self.api.post('trade_propose.php',body)
            if not isinstance(r.get('transaction_id'),int) or r.get('status')!='PENDING': raise UncertainWrite('Unexpected proposal response')
            intent.update(state=r['status'],transaction_id=r['transaction_id']); save(self.intent,intent)
            event(self.root,'proposal',r)
        except UncertainWrite:
            intent['state']='UNCERTAIN'; save(self.intent,intent); raise
        except Cooldown:
            intent['state']='NOT_ACCEPTED'; save(self.intent,intent); raise
        except ApiError as exc:
            intent['state']='REJECTED_REQUEST'; save(self.intent,intent); raise

def resized_eth_buy(q,t,policy,port,quote,sig):
    """Only reduce a custom ETH BUY; the caller still validates all rules."""
    plan=volatility_plan(t,sig,holding(port,'ETH'),quote['price'],port)
    if plan['action']!='BUY': raise ValueError('Fresh volatility plan no longer permits BUY')
    budget=dec(port['cash_balance'])*dec(t['position_fraction'])
    return quantity(min(quantity(q),bounded(budget,quote['price']),plan['max_quantity']))


class Guardian:
    def __init__(self,api,model,root,expected_label=''):
        self.api=api; self.model=model; self.root=Path(root); self.ev=Evidence(api,root); self.expected_label=expected_label
    def evaluate(self,o):
        policy,port,quotes=self.ev.context(o['symbol']); p=quotes[o['symbol']]['price']
        d=hard(o,policy,port,p)
        if d: return d
        if self.expected_label and o.get('trader_key_label')!=self.expected_label: return escalation('Unexpected trader key label; inspect API Keys')
        t=self.ev.matching(o); sig=self.ev.signal(quotes[o['symbol']],t)
        # Independently reject theory violations, using numeric requested quantity at the API boundary.
        candidate=quantity(o['requested_quantity'])
        resize=t['strategy']=='custom' and o['action']=='BUY'
        if resize: candidate=resized_eth_buy(candidate,t,policy,port,quotes[o['symbol']],sig)
        check={'symbol':o['symbol'],'action':o['action'],'quantity':float(candidate),'reasoning':o['reasoning']}
        validate_order(check,t,policy,port,quotes,{o['symbol']:sig})
        history=self.api.get('transactions.php',limit=50)['transactions']
        prior=[dec(r['executed_total']) for r in history if r['status']=='EXECUTED' and r.get('executed_total') is not None and dec(r['executed_total'])>0]
        if len(prior)>=5:
            ordered=sorted(prior); median=ordered[len(ordered)//2]
            if amount(o['requested_quantity'],p,o['action'])>median*3: return escalation('Order exceeds three times recent executed notional median')
        plan=volatility_plan(t,sig,holding(port,o['symbol']),p,port) if t['strategy']=='custom' else None
        plan_payload={k:str(v) if isinstance(v,Decimal) else v for k,v in plan.items()} if plan else None
        d=self.model.decide('guardian',{'order':o,'current_quote':quotes[o['symbol']],'policy':policy,'portfolio':port,'matching_theory':t,'signals':sig,'volatility_plan':plan_payload,'validated_candidate_quantity':str(candidate),'recent_transactions':history,'news':self.api.get('market_news.php')['news']})
        validate_review(d,o['requested_quantity'])
        if d['decision'] in ('APPROVE','MODIFY'):
            q=quantity(o['requested_quantity'] if d['decision']=='APPROVE' else d['modified_quantity'])
            if resize: q=min(q,candidate)
            policy,port,quotes=self.ev.context(o['symbol']); p=quotes[o['symbol']]['price']
            failed=hard(o,policy,port,p,q)
            if failed: return failed
            sig=self.ev.signal(quotes[o['symbol']],t)
            if resize: q=resized_eth_buy(q,t,policy,port,quotes[o['symbol']],sig)
            check['quantity']=float(q)
            validate_order(check,t,policy,port,quotes,{o['symbol']:sig})
            # Recheck hard rules on exactly the quantity that will be submitted.
            failed=hard(o,policy,port,p,q)
            if failed: return failed
            if resize and q<quantity(o['requested_quantity']):
                d={**d,'decision':'MODIFY','modified_quantity':float(q)}
                prefix='ETH BUY reduced to satisfy refreshed cash-fraction and allocation bounds. '
                d['reason']=(prefix+d['reason']).encode('utf8')[:8000].decode('utf8','ignore')
                d['rules_triggered']=list(d['rules_triggered'][:99])+['eth_buy_resize']
            validate_review(d,o['requested_quantity'])
        return d
    def sweep(self):
        # Recover uncertain reviews using authoritative transaction status before retry.
        for path in self.root.glob('review-*.json'):
            old=read(path)
            if old.get('state') in ('INTENT','UNCERTAIN'):
                rows=self.api.get('transactions.php',limit=200)['transactions']
                found=next((r for r in rows if r['transaction_id']==old['transaction_id']),None)
                if found and found['status']!='PENDING':
                    old.update(state=found['status']); save(path,old); event(self.root,'review_reconciled',found)
        batch=self.api.get('trade_pending.php',limit=2)
        for o in batch['pending']:
            try:
                try: d=self.evaluate(o)
                except Cooldown: raise
                except Exception as exc: d=escalation('Evidence or model validation failed: '+type(exc).__name__)
                validate_review(d,o['requested_quantity'])
                body={'transaction_id':o['transaction_id'],**d}
                path=self.root/f'review-{o["transaction_id"]}.json'
                save(path,{'state':'INTENT','transaction_id':o['transaction_id'],'order':o,'review':d})
                try:
                    r=self.api.post('trade_review.php',body)
                    if r.get('status') not in ('EXECUTED','BLOCKED','REJECTED','ESCALATED') or r.get('transaction_id')!=o['transaction_id']: raise UncertainWrite('Unexpected review result')
                    save(path,{'state':r['status'],'transaction_id':o['transaction_id'],'order':o,'review':d,'result':r})
                    event(self.root,'review_result',r)
                except UncertainWrite:
                    save(path,{'state':'UNCERTAIN','transaction_id':o['transaction_id'],'order':o,'review':d}); raise
            except Cooldown: raise
            except Exception as exc: event(self.root,'review_error',{'transaction_id':o.get('transaction_id'),'error_type':type(exc).__name__})
        return len(batch['pending'])
