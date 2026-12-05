import numpy as np
import pandas as pd
from dataclasses import dataclass

@dataclass
class StrategyConfig:
    risk_percent: float = 0.5
    max_daily_trades: int = 3
    min_score: int = 7
    max_spread_atr: float = 0.15
    atr_sl_multiplier: float = 1.5
    reward_ratio: float = 2.0
    require_h1_alignment: bool = True

class AymanTraderBTC:
    """Causal multi-timeframe BTC strategy. All inputs must be CLOSED candles."""
    def __init__(self, risk_percent=0.5, max_daily_trades=3, min_score=7, contract_size=1):
        self.config = StrategyConfig(risk_percent, max_daily_trades, min_score)
        self.contract_size = contract_size

    def prepare_data(self, df):
        if not isinstance(df, pd.DataFrame): raise TypeError('Input must be a pandas DataFrame')
        required=['open','high','low','close']
        if any(c not in df.columns for c in required): raise ValueError('Missing OHLC columns')
        d=df.copy()
        for c in required: d[c]=pd.to_numeric(d[c],errors='coerce')
        d=d.dropna(subset=required).reset_index(drop=True)
        if len(d)<3: raise ValueError('At least 3 candles are required')
        bad=(d.high<d.low)|(d.high<d.open)|(d.high<d.close)|(d.low>d.open)|(d.low>d.close)|(d[['open','high','low','close']]<=0).any(axis=1)
        if bad.any(): raise ValueError('Invalid OHLC candle data')
        return d

    def calculate_indicators(self, df):
        d=self.prepare_data(df)
        for n in (20,50,200): d[f'EMA_{n}']=d.close.ewm(span=n,adjust=False,min_periods=n).mean()
        delta=d.close.diff(); gain=delta.clip(lower=0); loss=-delta.clip(upper=0)
        ag=gain.ewm(alpha=1/14,adjust=False,min_periods=14).mean(); al=loss.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
        rs=ag/al.replace(0,np.nan); d['RSI']=100-100/(1+rs)
        d.loc[(al==0)&(ag>0),'RSI']=100; d.loc[(ag==0)&(al>0),'RSI']=0; d.loc[(ag==0)&(al==0),'RSI']=50
        pc=d.close.shift(); tr=pd.concat([d.high-d.low,(d.high-pc).abs(),(d.low-pc).abs()],axis=1).max(axis=1)
        d['ATR']=tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean()
        d['VOLUME_MA']=pd.to_numeric(d.volume,errors='coerce').rolling(20).mean() if 'volume' in d else np.nan
        return d

    # 3. Trend detection engine
    def detect_trend(self, df):
        r=df.iloc[-1]
        if not np.isfinite(r.get('EMA_200',np.nan)) or not np.isfinite(r.get('RSI',np.nan)): return {'direction':'NEUTRAL','strength':0}
        bull=r.close>r.EMA_50 and r.EMA_50>r.EMA_200 and r.RSI>=50
        bear=r.close<r.EMA_50 and r.EMA_50<r.EMA_200 and r.RSI<=50
        if bull:return {'direction':'BULLISH','strength':2}
        if bear:return {'direction':'BEARISH','strength':2}
        if r.close>r.EMA_50 and r.EMA_50>r.EMA_200:return {'direction':'BULLISH','strength':1}
        if r.close<r.EMA_50 and r.EMA_50<r.EMA_200:return {'direction':'BEARISH','strength':1}
        return {'direction':'NEUTRAL','strength':0}

    # 4. Market structure engine: pivots become visible only after two bars confirm them.
    def _confirmed_pivots(self, df, side, lookback=80):
        vals=df[side].to_numpy(dtype=float)
        if len(vals)<5: return []
        windows=np.lib.stride_tricks.sliding_window_view(vals,5)
        centers=vals[2:-2]
        if side=='high': mask=(centers==windows.max(axis=1)) & ((windows==centers[:,None]).sum(axis=1)==1)
        else: mask=(centers==windows.min(axis=1)) & ((windows==centers[:,None]).sum(axis=1)==1)
        indices=np.flatnonzero(mask)+2
        indices=indices[indices>=max(2,len(vals)-2-lookback)]
        return [(int(i),float(vals[i])) for i in indices]
    def detect_market_structure(self, df):
        d=df; hs=self._confirmed_pivots(d,'high'); ls=self._confirmed_pivots(d,'low'); close=float(d.close.iloc[-1])
        result={'structure':'RANGE','bos':None,'choch':None,'last_high':None,'last_low':None}
        if hs: result['last_high']=float(hs[-1][1])
        if ls: result['last_low']=float(ls[-1][1])
        bull=len(hs)>=2 and len(ls)>=2 and hs[-1][1]>hs[-2][1] and ls[-1][1]>ls[-2][1]
        bear=len(hs)>=2 and len(ls)>=2 and hs[-1][1]<hs[-2][1] and ls[-1][1]<ls[-2][1]
        if bull: result['structure']='BULLISH'
        elif bear: result['structure']='BEARISH'
        # BOS is a close beyond the most recent confirmed swing, regardless of full trend classification.
        if result['last_high'] is not None and close>result['last_high']: result['bos']='BULLISH'
        if result['last_low'] is not None and close<result['last_low']: result['bos']='BEARISH'
        if result['structure']=='BULLISH' and result['bos']=='BEARISH': result['choch']='BEARISH'
        elif result['structure']=='BEARISH' and result['bos']=='BULLISH': result['choch']='BULLISH'
        return result

    # 5. Liquidity sweep engine
    def detect_liquidity_sweep(self, df):
        d=df
        if len(d)<12:return {'signal':None,'level':None,'strength':0}
        c=d.iloc[-1]; prev=d.iloc[-min(21,len(d)-1):-1]
        hi=float(prev.high.max()); lo=float(prev.low.min())
        bull=c.low<lo and c.close>lo; bear=c.high>hi and c.close<hi
        if bull and bear:return {'signal':None,'level':None,'strength':0}
        if bull:return {'signal':'BULLISH','level':lo,'strength':1}
        if bear:return {'signal':'BEARISH','level':hi,'strength':1}
        return {'signal':None,'level':None,'strength':0}

    # 6. FVG engine: recent gaps, invalidated gaps excluded; no future candles.
    def detect_fvg(self, df):
        d=df
        if len(d)<3:return None
        start=max(2,len(d)-25)
        for i in range(len(d)-1,start-1,-1):
            a=d.iloc[i-2]; c=d.iloc[i]
            if c.low>a.high:
                bottom=float(a.high); top=float(c.low)
                later=d.iloc[i+1:]
                if len(later) and (later.low.min()<=bottom): continue
                return {'direction':'BULLISH','bottom':bottom,'top':top,'size':top-bottom,'index':i}
            if c.high<a.low:
                bottom=float(c.high); top=float(a.low)
                later=d.iloc[i+1:]
                if len(later) and (later.high.max()>=top): continue
                return {'direction':'BEARISH','bottom':bottom,'top':top,'size':top-bottom,'index':i}
        return None

    # 7. Order block engine
    def detect_order_block(self, df):
        d=self.calculate_indicators(df) if 'ATR' not in df else df
        if len(d)<8:return None
        # Search confirmed displacement candles in the recent 20 bars.
        for j in range(len(d)-1,max(2,len(d)-21),-1):
            impulse=d.iloc[j]; base=d.iloc[j-1]
            # Compare each impulse with ATR available at that candle, not today's ATR.
            atr=float(d.ATR.iloc[j])
            if not np.isfinite(atr) or atr<=0 or abs(impulse.close-impulse.open)<atr*0.8: continue
            if impulse.close>impulse.open and base.close<base.open and impulse.close>base.high:
                later=d.iloc[j+1:]
                if len(later) and later.close.min()<base.low: continue
                return {'direction':'BULLISH','bottom':float(base.low),'top':float(base.open),'index':j-1}
            if impulse.close<impulse.open and base.close>base.open and impulse.close<base.low:
                later=d.iloc[j+1:]
                if len(later) and later.close.max()>base.high: continue
                return {'direction':'BEARISH','bottom':float(base.open),'top':float(base.high),'index':j-1}
        return None

    # 8. Entry engine. Components are confluence, not mandatory checkboxes.
    def detect_entry(self, trend_1h, structure_15m, sweep_15m, fvg_5m, order_block_5m, df_1m):
        buy={}; sell={}
        def put(side,name,pts): (buy if side=='BUY' else sell).__setitem__(name,pts)
        if trend_1h['direction'] in ('BULLISH','BEARISH'): put('BUY' if trend_1h['direction']=='BULLISH' else 'SELL','trend_1h',2 if trend_1h.get('strength',1)>=2 else 1)
        if structure_15m['structure'] in ('BULLISH','BEARISH'): put('BUY' if structure_15m['structure']=='BULLISH' else 'SELL','structure_15m',2)
        for key in ('bos','choch'):
            val=structure_15m.get(key)
            if val in ('BULLISH','BEARISH'): put('BUY' if val=='BULLISH' else 'SELL',key+'_15m',2)
        if sweep_15m.get('signal') in ('BULLISH','BEARISH'): put('BUY' if sweep_15m['signal']=='BULLISH' else 'SELL','liquidity_sweep_15m',2)
        if fvg_5m: put('BUY' if fvg_5m['direction']=='BULLISH' else 'SELL','fvg_5m',1)
        if order_block_5m: put('BUY' if order_block_5m['direction']=='BULLISH' else 'SELL','order_block_5m',1)
        if len(df_1m)>=2:
            c=df_1m.iloc[-1]; p=df_1m.iloc[-2]
            if c.close>c.open and c.close>p.high: put('BUY','candle_confirmation_1m',2)
            elif c.close<c.open and c.close<p.low: put('SELL','candle_confirmation_1m',2)
            rsi=float(c.RSI) if 'RSI' in c and np.isfinite(c.RSI) else 50
            if 52<=rsi<=72:put('BUY','rsi_1m',1)
            elif 28<=rsi<=48:put('SELL','rsi_1m',1)
        bs=sum(buy.values()); ss=sum(sell.values())
        # H1 is the regime filter: do not enter against the established higher-timeframe trend.
        aligned_buy = (not self.config.require_h1_alignment or trend_1h['direction']=='BULLISH')
        aligned_sell = (not self.config.require_h1_alignment or trend_1h['direction']=='BEARISH')
        if aligned_buy and bs>=self.config.min_score and bs>ss:
            return {'direction':'BUY','score':bs,'buy_score':bs,'sell_score':ss,'components_buy':buy,'components_sell':sell,'reasons':list(buy)}
        if aligned_sell and ss>=self.config.min_score and ss>bs:
            return {'direction':'SELL','score':ss,'buy_score':bs,'sell_score':ss,'components_buy':buy,'components_sell':sell,'reasons':list(sell)}
        return {'direction':'WAIT','score':max(bs,ss),'buy_score':bs,'sell_score':ss,'components_buy':buy,'components_sell':sell,'reasons':[]}

    # 9. Risk engine: entry is executable quote; swing levels are BID prices.
    def calculate_risk(self,direction,entry,atr,structure,account_balance,spread=0):
        vals=[entry,atr,account_balance,spread]
        if not all(np.isfinite(x) for x in vals) or entry<=0 or atr<=0 or account_balance<=0 or spread<0:return None
        risk_money=account_balance*self.config.risk_percent/100; dist=atr*self.config.atr_sl_multiplier
        if direction=='BUY':
            swing=structure.get('last_low'); stop=entry-dist
            if swing is not None and np.isfinite(swing): stop=min(stop,float(swing))
            # BUY entry is ASK, stop is BID; spread is already reflected in entry quote.
            if stop>=entry:return None
            target=entry+(entry-stop)*self.config.reward_ratio
        elif direction=='SELL':
            swing=structure.get('last_high'); stop=entry+dist
            if swing is not None and np.isfinite(swing): stop=max(stop,float(swing)+spread)
            if stop<=entry:return None
            target=entry-(stop-entry)*self.config.reward_ratio
        else:return None
        sd=abs(entry-stop)
        if sd<=0:return None
        volume=risk_money/(sd*self.contract_size) if self.contract_size>0 else 0
        return {'entry':float(entry),'stop_loss':float(stop),'take_profit':float(target),'risk_money':float(risk_money),'volume':float(volume),'risk_reward':self.config.reward_ratio}

    # 10. Master signal engine
    def generate_signal(self,df_1h,df_15m,df_5m,df_1m,account_balance,spread=0,trades_today=0,daily_loss_percent=0):
        if trades_today>=self.config.max_daily_trades or daily_loss_percent>=2:return {'signal':'WAIT','reason':'Daily protection limit'}
        try:
            h=self.calculate_indicators(df_1h); m15=self.calculate_indicators(df_15m); m5=self.calculate_indicators(df_5m); m1=self.calculate_indicators(df_1m)
            trend=self.detect_trend(h); structure=self.detect_market_structure(m15); sweep=self.detect_liquidity_sweep(m15); fvg=self.detect_fvg(m5); ob=self.detect_order_block(m5)
            entry=self.detect_entry(trend,structure,sweep,fvg,ob,m1); direction=entry['direction']
            if direction=='WAIT':return {'signal':'WAIT','score':entry['score'],'reason':'No sufficiently strong setup'}
            bid=float(m1.close.iloc[-1]); atr=float(m1.ATR.iloc[-1]); quote=bid+spread if direction=='BUY' else bid
            if not np.isfinite(atr) or atr<=0 or spread>atr*self.config.max_spread_atr:return {'signal':'WAIT','reason':'Invalid ATR or excessive spread'}
            risk=self.calculate_risk(direction,quote,atr,structure,account_balance,spread)
            if risk is None:return {'signal':'WAIT','reason':'Risk calculation failed'}
            return {'signal':direction,'score':entry['score'],'confidence':entry['score'],'entry':risk['entry'],'stop_loss':risk['stop_loss'],'take_profit':risk['take_profit'],'volume':risk['volume'],'risk_money':risk['risk_money'],'risk_reward':risk['risk_reward'],'reasons':entry['reasons'],'trend_1h':trend['direction'],'structure_15m':structure['structure']}
        except Exception as exc:return {'signal':'ERROR','reason':str(exc)}

if __name__=='__main__': print('AymanTraderBTC loaded successfully.')
