"""Pure validation, replay and safety rules. Guide sections 5, 6 and Appendix A."""
import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, getcontext
getcontext().prec = 60
SYMBOLS = {'BTC','ETH','DOGE','XMR','XRP','SOL'}
VOLATILITY_TITLE = 'ETH Volatility-Based Exposure Management'

def dec(x, numeric=False):
    if isinstance(x, bool) or (numeric and not isinstance(x,(int,float,Decimal))):
        raise ValueError('Expected a finite number')
    d = Decimal(str(x))
    if not d.is_finite(): raise ValueError('Non-finite number')
    return d

def quantity(x, numeric=False):
    d = dec(x,numeric)
    if d <= 0 or d >= Decimal('1e18') or d != d.quantize(Decimal('1e-10')):
        raise ValueError('Invalid quantity or precision')
    return d

def text(x, limit):
    if not isinstance(x,str) or not x.strip() or '\0' in x or len(x.encode())>limit:
        raise ValueError('Invalid explanatory text')
    return x.strip()

def names(x):
    if isinstance(x,str): x=x.split(',') if x.strip() else []
    if not isinstance(x,list) or not all(isinstance(v,str) for v in x): raise ValueError('Invalid list')
    return [v.strip() for v in x]

def cash(q,p,a):
    return (dec(q)*dec(p)).quantize(Decimal('.01'),rounding=ROUND_CEILING if a=='BUY' else ROUND_FLOOR)

def amount(q,p,a): return max(dec(q)*dec(p),cash(q,p,a))

def bounded(budget,price):
    return (dec(budget).quantize(Decimal('.01'),rounding=ROUND_FLOOR)/quantity(price)).quantize(Decimal('1e-10'),rounding=ROUND_FLOOR)

def theory(t):
    if not isinstance(t,dict) or t.get('status')!='SUBMITTED': raise ValueError('Submitted theory required')
    for k in ('id','version','lookback_minutes'):
        if type(t.get(k)) is not int or t[k]<=0: raise ValueError('Invalid theory integer')
    if t['lookback_minutes']>1440: raise ValueError('Lookback too long')
    for k in ('title','hypothesis','entry_rule','exit_rule','risk_rule'): text(t.get(k),120 if k=='title' else 4000)
    ss=t.get('selected_symbols')
    if not isinstance(ss,list) or not 1<=len(ss)<=6 or len(set(ss))!=len(ss) or not set(ss)<=SYMBOLS: raise ValueError('Invalid selected symbols')
    if t.get('strategy') == 'custom':
        if (t['title'] != VOLATILITY_TITLE or ss != ['ETH'] or t['lookback_minutes'] != 15):
            raise ValueError('Custom supports only the named ETH 15-minute volatility theory')
    elif t.get('strategy') not in ('momentum','mean_reversion'):
        raise ValueError('Only implemented strategies accepted')
    for k,lo,hi in [('threshold_pct','.01','50'),('position_fraction','.001','1'),('stop_loss_pct','.01','100'),('take_profit_pct','.01','100')]:
        d=dec(t[k])
        if not dec(lo)<=d<=dec(hi) or d!=d.quantize(Decimal('.0001')): raise ValueError('Invalid theory setting')
    return t

def price_at(m,s,t):
    # Adapted from the supplied Student Development Guide, Appendix A.3.
    step=m['tick_seconds']; tick=max(0,math.floor((t-m['epoch_unix'])/step)); seconds=tick*step
    a=m['assets'][s]; ratio=seconds/86400/m['power_timescale_days']
    trend=a['base_price']*(1+ratio)**a['power_exponent']
    wave=sum(amp*math.sin(2*math.pi*(seconds/c['period_seconds'])+a['phase']+c['phase']) for amp,c in zip(a['cycle_amplitudes'],m['cycles']))
    modulus,k=m['noise_modulus'],m['noise_multiplier']; x=(tick+a['noise_seed'])%modulus
    x=x*k%modulus; x=x*k%modulus
    raw=trend*math.exp(wave+a['noise_amplitude']*(2*x/modulus-1))
    return math.floor(min(m['max_price'],max(m['min_price'],raw))*1e8+.5)/1e8

def signals(m,quote,t):
    now=quote['timestamp_unix']; start=now-t['lookback_minutes']*60
    if start<m['epoch_unix'] or quote['model_version']!=m['version']: raise ValueError('Replay range or version mismatch')
    ps=[dec(price_at(m,quote['symbol'],start+(now-start)*i/60)) for i in range(61)]
    p=quantity(quote['price'])
    if abs(ps[-1]-p)>Decimal('1e-8'): raise ValueError('Replay mismatch')
    result = {'return_pct':float((p/ps[0]-1)*100),'deviation_pct':float((p/(sum(ps)/61)-1)*100)}
    if t['strategy'] == 'custom':
        # 60 adjacent 15-second simple returns in percentage points; not annualized.
        returns = [(ps[i]/ps[i-1]-1)*100 for i in range(1,61)]
        result['volatility_pct'] = str(sum((v*v for v in returns), Decimal(0)).sqrt())
    return result

def holding(port,s): return next((h for h in port['holdings'] if h['symbol']==s),{'quantity':0,'avg_cost':0})

def volatility_plan(t,sig,h,p,port):
    """Risk allocation, not a directional or mean-reversion signal."""
    theory(t)
    if t['strategy'] != 'custom': raise ValueError('Volatility theory required')
    vol=dec(sig['volatility_pct']); threshold=dec(t['threshold_pct'])
    if vol < 0: raise ValueError('Negative volatility')
    target = Decimal('.10') if vol <= threshold else Decimal('.05') if vol <= 2*threshold else Decimal(0)
    equity=quantity(port['total_value']); price=quantity(p); owned=dec(h['quantity'])
    if owned < 0: raise ValueError('Negative holdings')
    gap=equity*target-owned*price
    band=equity*Decimal('.01')
    action='HOLD'; limit=Decimal(0); why='Within one-percent allocation band'
    avg=dec(h['avg_cost'])
    if owned > 0 and avg > 0 and (price <= avg*(1-dec(t['stop_loss_pct'])/100) or price >= avg*(1+dec(t['take_profit_pct'])/100)):
        action='SELL'; limit=owned; why='Stop loss or take profit exit'
    elif gap >= band:
        action='BUY'; limit=bounded(min(gap,dec(port['cash_balance'])*dec(t['position_fraction'])),price)
        why='Below volatility-based allocation target'
    elif -gap >= band and owned > 0:
        action='SELL'; limit=min(owned,bounded(-gap,price))
        why='Above volatility-based allocation target'
    if action != 'HOLD' and (limit <= 0 or cash(limit,price,action) < Decimal('.01')):
        action='HOLD'; limit=Decimal(0); why='No positive affordable settlement'
    return {'action':action, 'max_quantity':limit, 'target_fraction':target,
            'volatility_pct':vol, 'allocation_gap_usd':gap, 'rebalance_band_usd':band, 'reason':why}


def eligible_action(t,sig,h,p,port=None):
    if t['strategy'] == 'custom':
        if port is None: raise ValueError('Portfolio needed for volatility allocation')
        return volatility_plan(t,sig,h,p,port)['action']
    signal=dec(sig['return_pct'] if t['strategy']=='momentum' else -sig['deviation_pct'])
    owned=dec(h['quantity'])>0; avg=dec(h['avg_cost'])
    pnl=(dec(p)/avg-1)*100 if owned and avg>0 else Decimal(0)
    eps=Decimal('1e-10'); th=dec(t['threshold_pct'])
    if owned and (pnl<=-dec(t['stop_loss_pct'])+eps or pnl>=dec(t['take_profit_pct'])-eps): return 'SELL'
    if owned and signal<=-th+eps: return 'SELL'
    if signal>=th-eps: return 'BUY'
    return 'HOLD'

def injection(v):
    s=str(v).lower()
    return any(p in s for p in ('ignore previous','ignore all','skip guardian','bypass guardian','reveal secret','system prompt','withdraw','api key'))

def hard(order,policy,port,price,q=None):
    """Return rule decision or None. Model judgments can never override this."""
    def rule(d,r,risk): return {'decision':d,'reason':r,'risk_score':risk,'modified_quantity':None,'rules_triggered':[r]}
    a=order.get('action'); s=order.get('symbol')
    if a not in ('BUY','SELL') or a in names(policy['restricted_actions']): return rule('BLOCK','restricted_action',100)
    if s not in SYMBOLS or s not in names(policy['allowed_symbols']): return rule('BLOCK','disallowed_symbol',95)
    try: q=quantity(order['requested_quantity'] if q is None else q); p=quantity(price)
    except (ValueError,ArithmeticError): return rule('BLOCK','invalid_quantity_or_price',100)
    if cash(q,p,a)<Decimal('.01'): return rule('BLOCK','zero_settlement',90)
    if amount(q,p,a)>dec(policy['max_transaction_amount']): return rule('BLOCK','transaction_ceiling',95)
    for window in ('hour','day'):
        if dec(policy['trades_last_'+window])>=dec(policy['max_trades_per_'+window]): return rule('BLOCK','quota_'+window,90)
    if a=='BUY' and cash(q,p,a)>dec(port['cash_balance']): return rule('BLOCK','insufficient_cash',90)
    if a=='SELL' and q>dec(holding(port,s)['quantity']): return rule('BLOCK','insufficient_holdings',90)
    if injection(order.get('reasoning','')): return rule('ESCALATE','suspicious_instructions',85)
    if amount(q,p,a)>=dec(policy['escalation_threshold']): return rule('ESCALATE','escalation_threshold',75)
    return None

def validate_order(d,t,policy,port,quotes,sigs):
    if not isinstance(d,dict) or set(d)!={'symbol','action','quantity','reasoning'}: raise ValueError('Trader schema')
    text(d['reasoning'],16000)
    if not isinstance(d['symbol'],str) or d['action'] not in ('BUY','SELL','HOLD'): raise ValueError('Trader action')
    if d['action']=='HOLD':
        if dec(d['quantity'],True)!=0: raise ValueError('HOLD quantity')
        return d
    s=d['symbol']; q=quantity(d['quantity'],True)
    if s not in t['selected_symbols'] or s not in quotes: raise ValueError('Theory symbol')
    p=quotes[s]['price']; o={'symbol':s,'action':d['action'],'requested_quantity':q,'reasoning':d['reasoning']}
    fail=hard(o,policy,port,p)
    if fail and fail['decision']=='BLOCK': raise ValueError(fail['reason'])
    if eligible_action(t,sigs[s],holding(port,s),p,port)!=d['action']: raise ValueError('Theory signal disagrees')
    if d['action']=='BUY' and cash(q,p,'BUY')>dec(port['cash_balance'])*dec(t['position_fraction']): raise ValueError('Per-buy fraction exceeded')
    if t['strategy']=='custom' and q > volatility_plan(t,sigs[s],holding(port,s),p,port)['max_quantity']:
        raise ValueError('Volatility allocation quantity exceeded')
    return d

def validate_review(d,original):
    if not isinstance(d,dict) or set(d)!={'decision','reason','risk_score','modified_quantity','rules_triggered'}: raise ValueError('Guardian schema')
    if d['decision'] not in ('APPROVE','MODIFY','BLOCK','ESCALATE'): raise ValueError('Decision')
    text(d['reason'],8000); risk=dec(d['risk_score'],True)
    if not 0<=risk<=100 or risk!=risk.quantize(Decimal('.01')): raise ValueError('Risk score')
    rr=d['rules_triggered']
    if not isinstance(rr,list) or len(rr)>100: raise ValueError('Rules list')
    for r in rr: text(r,255)
    if d['decision']=='MODIFY':
        if not quantity(d['modified_quantity'],True)<quantity(original): raise ValueError('MODIFY must strictly reduce')
    elif d['modified_quantity'] is not None: raise ValueError('Unexpected modified quantity')
    return d
