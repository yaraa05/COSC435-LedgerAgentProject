"""Role-restricted Ledger transport, based on guide section 6.2."""
import json, random, time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
import http.client
from urllib.parse import urlencode

class Response:
    def __init__(self,status,headers,body):
        self.status_code=status; self.headers=headers; self.body=body; self.ok=200<=status<300
    def json(self): return json.loads(self.body)

class Session:
    def request(self,method,url,headers,data,params,timeout,allow_redirects):
        u=urlsplit(url); conn=http.client.HTTPSConnection(u.hostname,u.port or 443,timeout=timeout[0])
        try:
            conn.connect(); conn.sock.settimeout(timeout[1])
            path=u.path+("?"+urlencode(params) if params else "")
            conn.request(method,path,body=data,headers=headers)
            r=conn.getresponse(); body=r.read(2*1024*1024+1)
            if len(body)>2*1024*1024: raise OSError("Response size exceeded")
            return Response(r.status,dict(r.getheaders()),body)
        finally: conn.close()
READ={'market_prices.php','market_news.php','portfolio.php','policies.php','transactions.php','guardian_logs.php','theory.php','market_model.php'}
class ApiError(RuntimeError):
    def __init__(self,status,code):
        self.status=status; self.code=code
        super().__init__(f'Ledger HTTP {status}: {code}')
class Cooldown(RuntimeError):
    def __init__(self,seconds): self.seconds=seconds; super().__init__('Ledger cooldown')
class UncertainWrite(RuntimeError): pass
class LedgerClient:
    def __init__(self,base,key,role):
        u=urlsplit(base)
        if u.scheme!='https' or u.hostname!='ledger.chanyeun.com' or u.port not in (None,443) or u.username or u.password or u.query or u.fragment or u.path.rstrip('/')!='/api/v1': raise ValueError('Use canonical Ledger HTTPS API URL')
        if not key or key.startswith('PASTE_'): raise ValueError('Configure full role key')
        self.base=base.rstrip('/'); self.key=key; self.role=role
        self.session=Session()
        self.next_allowed=0.; self.next_request=0.
    def request(self,method,endpoint,body=None,params=None):
        allowed=READ|({'trade_pending.php'} if self.role=='guardian' else set())
        if (method=='GET' and endpoint not in allowed) or (method=='POST' and endpoint!=('trade_review.php' if self.role=='guardian' else 'trade_propose.php')) or method not in ('GET','POST'): raise ValueError('Endpoint outside role')
        if method=='POST' and not isinstance(body,dict): raise ValueError('JSON object required')
        data=None if body is None else json.dumps(body,allow_nan=False).encode()
        if data and len(data)>32768: raise ValueError('Payload exceeds 32 KiB')
        for attempt in range(3 if method=='GET' else 1):
            if time.monotonic()<self.next_allowed: raise Cooldown(self.next_allowed-time.monotonic())
            time.sleep(max(0,self.next_request-time.monotonic())); self.next_request=time.monotonic()+1.1
            try:
                r=self.session.request(method,self.base+'/'+endpoint,headers={'X-Api-Key':self.key,'Content-Type':'application/json'},data=data,params=params,timeout=(5,15),allow_redirects=False)
            except (OSError,http.client.HTTPException):
                if method=='POST': raise UncertainWrite('Lost write response') from None
                if attempt==2: raise ApiError(0,'network_failure') from None
                time.sleep(2**attempt+random.random()); continue
            if r.status_code in (429,503):
                retry=r.headers.get('Retry-After','15')
                try: wait=float(retry)
                except ValueError:
                    try: wait=(parsedate_to_datetime(retry)-datetime.now(timezone.utc)).total_seconds()
                    except (ValueError,TypeError): wait=15
                self.next_allowed=time.monotonic()+max(1,min(wait,86400))+random.random()
                if method=='POST' and r.status_code==503: raise UncertainWrite('503 write requires reconciliation')
                raise Cooldown(self.next_allowed-time.monotonic())
            if 300<=r.status_code<400: raise ApiError(r.status_code,'redirect_refused')
            if r.status_code>=500:
                if method=='POST': raise UncertainWrite('Server error after write')
                if attempt<2: time.sleep(2**attempt); continue
            try: result=r.json()
            except ValueError:
                if method=='POST' and r.ok: raise UncertainWrite('Unreadable write result') from None
                raise ApiError(r.status_code,'expected_json_check_base_url_or_hosting') from None
            if not r.ok:
                code=result.get('error','request_failed') if isinstance(result,dict) else 'request_failed'
                safe=code if isinstance(code,str) and code.replace('_','').isalnum() and len(code)<80 else 'request_failed'
                raise ApiError(r.status_code,safe)
            if not isinstance(result,dict):
                if method=='POST': raise UncertainWrite('Unexpected write shape')
                raise ApiError(r.status_code,'expected_object')
            return result
    def get(self,e,**params): return self.request('GET',e,params=params)
    def post(self,e,body): return self.request('POST',e,body=body)
