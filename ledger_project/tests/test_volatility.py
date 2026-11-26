"""Offline ETH volatility allocation tests; no external API calls."""
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch
from decimal import Decimal
from core import (VOLATILITY_TITLE, theory, signals, volatility_plan,
                  eligible_action, validate_order)
from agents import Trader, Guardian
from test_project import T, P, M, APP

V={**T,'title':VOLATILITY_TITLE,'strategy':'custom','selected_symbols':['ETH'],
   'lookback_minutes':15,'threshold_pct':.5,'position_fraction':.01,
   'stop_loss_pct':1,'take_profit_pct':2}
POL={**P,'allowed_symbols':['ETH'],'max_transaction_amount':10000,'escalation_threshold':2000}
Q={'ETH':{'symbol':'ETH','price':100,'timestamp_unix':3600,'model_version':'test'}}

def portfolio(units=0):
    return {'cash_balance':100000-units*100,'total_value':100000,
            'holdings':[{'symbol':'ETH','quantity':units,'avg_cost':100}] if units else []}

def held(units=0):return {'symbol':'ETH','quantity':units,'avg_cost':100}
def sig(vol=.2, ret=-1, dev=-1):return {'volatility_pct':str(vol),'return_pct':ret,'deviation_pct':dev}
def decision(action,q):return {'symbol':'ETH','action':action,'quantity':q,'reasoning':'Volatility allocation adjustment'}

class VolatilityRules(unittest.TestCase):
    def test_named_eth_custom_theory_accepted(self):
        self.assertEqual(theory(V)['strategy'],'custom')

    def test_other_custom_theories_rejected(self):
        for change in ({'title':'Other theory'},{'selected_symbols':['BTC']},{'lookback_minutes':60}):
            with self.subTest(change=change),self.assertRaises(ValueError):theory({**V,**change})

    def test_regime_boundaries(self):
        for vol,target in [(0,'.10'),(.5,'.10'),(.50001,'.05'),(1,'.05'),(1.00001,'0')]:
            with self.subTest(vol=vol):
                self.assertEqual(volatility_plan(V,sig(vol),held(),100,portfolio())['target_fraction'],Decimal(target))

    def test_negative_volatility_rejected(self):
        with self.assertRaises(ValueError):volatility_plan(V,sig(-1),held(),100,portfolio())

    def test_direction_does_not_control_entry(self):
        for ret,dev in [(-2,-3),(2,3),(0,0)]:
            self.assertEqual(eligible_action(V,sig(.2,ret,dev),held(),100,portfolio()),'BUY')

    def test_buy_is_limited_to_cash_fraction(self):
        plan=volatility_plan(V,sig(),held(),100,portfolio())
        self.assertEqual(plan['max_quantity'],10)
        validate_order(decision('BUY',10),V,POL,portfolio(),Q,{'ETH':sig()})
        with self.assertRaises(ValueError):validate_order(decision('BUY',10.01),V,POL,portfolio(),Q,{'ETH':sig()})

    def test_hold_inside_rebalance_band(self):
        self.assertEqual(volatility_plan(V,sig(),held(95),100,portfolio(95))['action'],'HOLD')

    def test_hold_at_target(self):
        self.assertEqual(volatility_plan(V,sig(),held(100),100,portfolio(100))['action'],'HOLD')

    def test_sell_when_target_falls(self):
        plan=volatility_plan(V,sig(.75),held(100),100,portfolio(100))
        self.assertEqual(plan['action'],'SELL');self.assertEqual(plan['max_quantity'],50)
        validate_order(decision('SELL',50),V,POL,portfolio(100),Q,{'ETH':sig(.75)})
        with self.assertRaises(ValueError):validate_order(decision('SELL',51),V,POL,portfolio(100),Q,{'ETH':sig(.75)})

    def test_high_volatility_exits_and_does_not_buy(self):
        self.assertEqual(volatility_plan(V,sig(2),held(100),100,portfolio(100))['max_quantity'],100)
        self.assertEqual(volatility_plan(V,sig(2),held(),100,portfolio())['action'],'HOLD')
        with self.assertRaises(ValueError):validate_order(decision('BUY',1),V,POL,portfolio(),Q,{'ETH':sig(2)})

    def test_stop_loss_overrides_low_volatility_target(self):
        self.assertEqual(volatility_plan(V,sig(),held(20),99,portfolio(20))['action'],'SELL')

    def test_take_profit_overrides_low_volatility_target(self):
        self.assertEqual(volatility_plan(V,sig(),held(20),102,portfolio(20))['action'],'SELL')

    def test_bad_model_values_and_policy_still_rejected(self):
        for value in [True,-1,float('nan'),float('inf'),1000]:
            with self.subTest(value=value),self.assertRaises((ValueError,ArithmeticError)):
                validate_order(decision('BUY',value),V,POL,portfolio(),Q,{'ETH':sig()})
        with self.assertRaises(ValueError):validate_order(decision('BUY',1),V,{**POL,'trades_last_hour':10},portfolio(),Q,{'ETH':sig()})

    def test_volatility_formula_matches_sixty_adjacent_returns(self):
        quotes=[round(100*(1.001**i),8) for i in range(61)]
        m={**M,'assets':{'ETH':M['assets']['BTC']}}
        with patch('core.price_at',side_effect=quotes):
            result=signals(m,{**Q['ETH'],'price':quotes[-1]},V)
        self.assertAlmostEqual(float(result['volatility_pct']),(.1**2*60)**.5,places=7)

    def test_flat_prices_have_zero_volatility(self):
        m={**M,'assets':{'ETH':M['assets']['BTC']}}
        self.assertEqual(Decimal(signals(m,Q['ETH'],V)['volatility_pct']),0)

class VolatilityOrchestration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.api=Mock();self.model=Mock();self.root=Path(self.tmp.name)

    def test_trader_supplies_allocation_and_proposes_with_theory_id(self):
        tr=Trader(self.api,self.model,self.root);tr.reconcile=Mock(return_value=True)
        tr.ev.context=Mock(return_value=(POL,portfolio(),Q));tr.ev.signal=Mock(return_value=sig())
        self.api.get.side_effect=lambda e,**kw: {'theory':V} if e=='theory.php' else {'news':[]}
        self.api.post.return_value={'transaction_id':99,'status':'PENDING'}
        self.model.decide.return_value=decision('BUY',1)
        tr.cycle()
        payload=self.model.decide.call_args.args[1]
        self.assertEqual(payload['bounds']['ETH']['eligible_action'],'BUY')
        self.assertEqual(payload['bounds']['ETH']['volatility_plan']['target_fraction'],'0.10')
        self.assertEqual(self.api.post.call_args.args[1]['theory_id'],V['id'])

    def guardian(self):
        g=Guardian(self.api,self.model,self.root)
        g.ev.context=Mock(return_value=(POL,portfolio(),Q));g.ev.matching=Mock(return_value=V)
        g.ev.signal=Mock(return_value=sig())
        self.api.get.side_effect=lambda e,**kw: {'transactions':[]} if e=='transactions.php' else {'news':[]}
        self.model.decide.return_value=deepcopy(APP)
        return g

    def test_guardian_receives_independent_allocation_plan(self):
        g=self.guardian()
        order={'symbol':'ETH','action':'BUY','requested_quantity':1,'reasoning':'Volatility allocation'}
        self.assertEqual(g.evaluate(order)['decision'],'APPROVE')
        self.assertEqual(self.model.decide.call_args.args[1]['volatility_plan']['action'],'BUY')
        self.assertEqual(g.ev.context.call_count,2)

    def test_final_volatility_change_prevents_approval(self):
        g=self.guardian();g.ev.signal.side_effect=[sig(.2),sig(2)]
        with self.assertRaises(ValueError):
            g.evaluate({'symbol':'ETH','action':'BUY','requested_quantity':1,'reasoning':'Volatility allocation'})
        self.api.post.assert_not_called()

    def test_guardian_rejects_overselling_allocation_before_model(self):
        g=self.guardian();g.ev.context.return_value=({**POL,'escalation_threshold':10000},portfolio(100),Q);g.ev.signal.return_value=sig(.75)
        # Below transaction cap and holdings, but above the allocation excess.
        with self.assertRaises(ValueError):
            g.evaluate({'symbol':'ETH','action':'SELL','requested_quantity':51,'reasoning':'Volatility allocation'})
        self.model.decide.assert_not_called()

if __name__=='__main__':unittest.main()
