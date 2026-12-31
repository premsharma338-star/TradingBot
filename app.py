import os
import json
import time
import requests
from datetime import datetime, timedelta
import streamlit as st
import yfinance as yf
import ta
import pandas as pd
import plotly.graph_objects as go
import pyotp
from SmartApi import SmartConnect
from google import genai

st.set_page_config(page_title="Live Angel One + Ultra Pro Terminal", layout="wide")
st.title("Live Intraday Ultra Pro Scanner (3m Closed Candle + ADX 20 + Daily Lock)")

TRADES_FILE = "paper_trades.csv"
CONFIG_FILE = "angel_config.json"
INITIAL_BALANCE = 100000.0

def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {"api_key": "", "client_id": "", "mpin": "", "totp": "", "gemini_key": ""}

def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f)

saved_cfg = load_config()

# --- AUTO-CONNECT ANGEL ONE ON LOAD / REFRESH ---
if not st.session_state.get("angel_connected", False) and not st.session_state.get("auto_login_tried", False):
    st.session_state["auto_login_tried"] = True
    if all(saved_cfg.get(k) for k in ["api_key", "client_id", "mpin", "totp"]):
        try:
            smart_auto = SmartConnect(api_key=saved_cfg["api_key"].strip())
            totp_auto = pyotp.TOTP(saved_cfg["totp"].strip()).now()
            data_auto = smart_auto.generateSession(saved_cfg["client_id"].strip(), saved_cfg["mpin"].strip(), totp_auto)
            if data_auto and data_auto.get("status"):
                st.session_state["smart_obj"] = smart_auto
                st.session_state["angel_connected"] = True
        except Exception:
            pass

# Sirf Nifty 50, Bank Nifty aur Sensex (fast scan ke liye)
symbols = {
    "Nifty 50": {"yf": "^NSEI", "exch": "NSE", "sym": "Nifty 50", "token": "99926000", "opt_exch": "NFO", "opt_name": "NIFTY", "step": 50, "is_index": True, "lot_size": 75},
    "Bank Nifty": {"yf": "^NSEBANK", "exch": "NSE", "sym": "Nifty Bank", "token": "99926009", "opt_exch": "NFO", "opt_name": "BANKNIFTY", "step": 100, "is_index": True, "lot_size": 30},
    "Sensex": {"yf": "^BSESN", "exch": "BSE", "sym": "SENSEX", "token": "99919000", "opt_exch": "BFO", "opt_name": "SENSEX", "step": 100, "is_index": True, "lot_size": 20},
}

# --- REAL-TIME ANGEL ONE CANDLE DATA (3-MINUTE) ---
def get_angel_candles(smart_obj, exchange, token, interval="THREE_MINUTE", days_back=5):
    try:
        now = datetime.now()
        from_dt = (now - timedelta(days=days_back)).strftime("%Y-%m-%d 09:15")
        to_dt = now.strftime("%Y-%m-%d %H:%M")
        params = {
            "exchange": str(exchange).strip(),
            "symboltoken": str(token).split(".")[0].strip(),
            "interval": interval,
            "fromdate": from_dt,
            "todate": to_dt,
        }
        res = smart_obj.getCandleData(params)
        if res and res.get("status") and res.get("data"):
            df = pd.DataFrame(res["data"], columns=["Datetime", "Open", "High", "Low", "Close", "Volume"])
            df["Datetime"] = pd.to_datetime(df["Datetime"])
            df.set_index("Datetime", inplace=True)
            for c in ["Open", "High", "Low", "Close", "Volume"]:
                df[c] = pd.to_numeric(df[c], errors="coerce")
            return df.dropna()
    except Exception:
        pass
    return pd.DataFrame()

@st.cache_data(ttl=30, show_spinner=False)
def get_yf_data(sym, interval="5m"):
    return yf.download(sym, period="5d" if interval == "15m" else "1d", interval=interval, progress=False)

def get_live_and_15m_data(smart_obj, angel_on, cfg):
    candle_src = "yfinance (Delayed)"
    df3 = pd.DataFrame()
    df15 = pd.DataFrame()
    if angel_on and smart_obj:
        df3 = get_angel_candles(smart_obj, cfg["exch"], cfg["token"], "THREE_MINUTE", days_back=5)
        df15 = get_angel_candles(smart_obj, cfg["exch"], cfg["token"], "FIFTEEN_MINUTE", days_back=5)
        if not df3.empty and len(df3) >= 20:
            candle_src = "Angel One LIVE (3m Candles)"
    if df3.empty:
        df3 = get_yf_data(cfg["yf"], "5m")
    if df15.empty:
        df15 = get_yf_data(cfg["yf"], "15m")
    return df3, df15, candle_src

# --- LIVE EXIT ALERT HELPER ---
def check_live_exit_alert(side, asset_type, opt_type, entry_p, live_p, sl_v, tgt_v, held_min=0, max_hold_min=30, net_live=0.0, e9=None, e20=None, vwap=None, adx_v=None, spot_p=None):
    alerts = []
    if held_min >= max_hold_min and net_live <= 200:
        alerts.append(f"⏳ Time Exit Alert: Trade ko {int(held_min)} min ho gaye (limit: {int(max_hold_min)} min) aur momentum slow hai — nikalna safe ho sakta hai.")
    if tgt_v > 0:
        if side == "BUY" and entry_p < live_p < tgt_v and (tgt_v - entry_p) > 0 and ((tgt_v - live_p) / (tgt_v - entry_p)) <= 0.20:
            alerts.append(f"🎯 Target se sirf ₹{tgt_v - live_p:.2f} door! Profit book karna safe ho sakta hai.")
        elif side == "SELL" and tgt_v < live_p < entry_p and (entry_p - tgt_v) > 0 and ((live_p - tgt_v) / (entry_p - tgt_v)) <= 0.20:
            alerts.append(f"🎯 Target se sirf ₹{live_p - tgt_v:.2f} door! Profit book karna safe ho sakta hai.")
    if sl_v > 0:
        if side == "BUY" and sl_v < live_p < entry_p and (entry_p - sl_v) > 0 and ((live_p - sl_v) / (entry_p - sl_v)) <= 0.25:
            alerts.append(f"🚨 SL ke bilkul paas (₹{live_p - sl_v:.2f} bacha)!")
        elif side == "SELL" and entry_p < live_p < sl_v and (sl_v - entry_p) > 0 and ((sl_v - live_p) / (sl_v - entry_p)) <= 0.25:
            alerts.append(f"🚨 SL ke bilkul paas (₹{sl_v - live_p:.2f} bacha)!")
    if adx_v is not None and adx_v < 20:
        alerts.append(f"⚠️ Sideways Alert: ADX sirf {adx_v:.1f} hai — theta/chop risk badhega.")
    if e9 is not None and e20 is not None and vwap is not None and spot_p is not None:
        is_bearish_now = (e9 < e20) and (spot_p < vwap)
        is_bullish_now = (e9 > e20) and (spot_p > vwap)
        if asset_type == "OPTION":
            if opt_type == "CE" and is_bearish_now:
                alerts.append("⚠️ CALL reversal: Candle EMA9/20 aur VWAP ke neeche hai — EXIT ALERT!")
            elif opt_type == "PE" and is_bullish_now:
                alerts.append("⚠️ PUT reversal: Candle EMA9/20 aur VWAP ke upar hai — EXIT ALERT!")
        else:
            if side == "BUY" and is_bearish_now:
                alerts.append("⚠️ Trend reversal: BUY ke khilaf (EMA9<20 & Price<VWAP) — EXIT ALERT!")
            elif side == "SELL" and is_bullish_now:
                alerts.append("⚠️ Trend reversal: SELL ke khilaf (EMA9>20 & Price>VWAP) — EXIT ALERT!")
    return alerts

# --- ULTRA PRO 7-POINT ENGINE (3m CLOSED CANDLE LOCK + ADX >= 20) ---
def analyze_strength(df, df15, current_price, is_index, step):
    sig_df = df.iloc[:-1] if len(df) > 2 else df
    close = sig_df["Close"].squeeze()
    high = sig_df["High"].squeeze()
    low = sig_df["Low"].squeeze()
    vol = sig_df["Volume"].squeeze().replace(0, 1)
    sig_price = float(close.iloc[-1])

    ema9 = ta.trend.EMAIndicator(close=close, window=min(9, len(close))).ema_indicator()
    ema20 = ta.trend.EMAIndicator(close=close, window=min(20, len(close))).ema_indicator()
    rsi = ta.momentum.RSIIndicator(close=close, window=14).rsi() if len(close) >= 15 else pd.Series([50.0] * len(close), index=close.index)

    if len(close) >= 28:
        adx = ta.trend.ADXIndicator(high=high, low=low, close=close, window=14).adx()
        adx_v = float(adx.iloc[-1]) if pd.notna(adx.iloc[-1]) else 0.0
    else:
        adx = pd.Series([0.0] * len(close), index=close.index)
        adx_v = 0.0

    atr = ta.volatility.AverageTrueRange(high=high, low=low, close=close, window=14).average_true_range() if len(close) >= 15 else pd.Series([sig_price * 0.005] * len(close), index=close.index)

    typical_price = (high + low + close) / 3
    vwap = (typical_price * vol).cumsum() / vol.cumsum()
    avg_vol = vol.rolling(10).mean()

    e9_v = float(ema9.iloc[-1]) if pd.notna(ema9.iloc[-1]) else sig_price
    e20_v = float(ema20.iloc[-1]) if pd.notna(ema20.iloc[-1]) else sig_price
    r_v = float(rsi.iloc[-1]) if pd.notna(rsi.iloc[-1]) else 50.0
    atr_v = float(atr.iloc[-1]) if pd.notna(atr.iloc[-1]) and float(atr.iloc[-1]) > 0 else (sig_price * 0.005)
    vwap_v = float(vwap.iloc[-1])
    vol_now = float(vol.iloc[-1])
    vol_avg = float(avg_vol.iloc[-1]) if pd.notna(avg_vol.iloc[-1]) and float(avg_vol.iloc[-1]) > 0 else vol_now
    vol_ratio = vol_now / vol_avg if vol_avg > 0 else 1.0

    today_date = sig_df.index[-1].date() if hasattr(sig_df.index[-1], "date") else None
    today_df = sig_df[sig_df.index.date == today_date] if today_date is not None else sig_df
    orb_src = today_df if len(today_df) >= 5 else sig_df
    orb_high = float(orb_src["High"].squeeze().iloc[:5].max())
    orb_low = float(orb_src["Low"].squeeze().iloc[:5].min())
    orb_status = "ORB BREAKOUT ↑" if sig_price > orb_high else ("ORB BREAKDOWN ↓" if sig_price < orb_low else "Inside ORB")

    trend_15m = "NEUTRAL"
    if df15 is not None and not df15.empty and len(df15) >= 20:
        if hasattr(df15.columns, "levels"):
            df15.columns = df15.columns.get_level_values(0)
        c15 = df15["Close"].squeeze()
        e9_15 = ta.trend.EMAIndicator(close=c15, window=9).ema_indicator().iloc[-1]
        e20_15 = ta.trend.EMAIndicator(close=c15, window=20).ema_indicator().iloc[-1]
        if float(e9_15) > float(e20_15):
            trend_15m = "BULLISH"
        elif float(e9_15) < float(e20_15):
            trend_15m = "BEARISH"

    day_high = float(today_df["High"].squeeze().max())
    day_low = float(today_df["Low"].squeeze().min())
    atm = int(round(current_price / step) * step)

    buy_score, sell_score = 0, 0
    reasons_buy, reasons_sell = [], []

    if e9_v > e20_v:
        buy_score += 1; reasons_buy.append("EMA9>20")
    else:
        sell_score += 1; reasons_sell.append("EMA9<20")

    if sig_price >= vwap_v:
        buy_score += 1; reasons_buy.append("Price>=VWAP")
    else:
        sell_score += 1; reasons_sell.append("Price<=VWAP")

    if 50 <= r_v <= 72:
        buy_score += 1; reasons_buy.append(f"RSI({r_v:.0f})")
    elif 28 <= r_v < 50:
        sell_score += 1; reasons_sell.append(f"RSI({r_v:.0f})")

    if adx_v >= 20:
        if buy_score >= sell_score:
            buy_score += 1; reasons_buy.append(f"ADX({adx_v:.0f})")
        else:
            sell_score += 1; reasons_sell.append(f"ADX({adx_v:.0f})")

    if vol_ratio >= 1.2:
        if buy_score >= sell_score:
            buy_score += 1; reasons_buy.append(f"Vol({vol_ratio:.1f}x)")
        else:
            sell_score += 1; reasons_sell.append(f"Vol({vol_ratio:.1f}x)")

    if trend_15m == "BULLISH":
        buy_score += 1; reasons_buy.append("15m Bull")
    elif trend_15m == "BEARISH":
        sell_score += 1; reasons_sell.append("15m Bear")

    if orb_status == "ORB BREAKOUT ↑":
        buy_score += 1; reasons_buy.append("ORB↑")
    elif orb_status == "ORB BREAKDOWN ↓":
        sell_score += 1; reasons_sell.append("ORB↓")

    if buy_score >= sell_score:
        atr_sl = round(current_price - (1.5 * atr_v), 2)
        atr_tgt = round(current_price + (3.0 * atr_v), 2)
    else:
        atr_sl = round(current_price + (1.5 * atr_v), 2)
        atr_tgt = round(current_price - (3.0 * atr_v), 2)

    if adx_v < 20:
        status = "NO TRADE / SIDEWAYS"
        score_str = f"ADX Low ({adx_v:.1f} < 20)"
    elif buy_score >= 5 and buy_score > sell_score:
        status = f"ULTRA BUY CALL ({atm} CE)" if is_index else "ULTRA STRONG BUY"
        score_str = f"{buy_score}/7 ({', '.join(reasons_buy)})"
    elif sell_score >= 5 and sell_score > buy_score:
        status = f"ULTRA BUY PUT ({atm} PE)" if is_index else "ULTRA STRONG SELL"
        score_str = f"{sell_score}/7 ({', '.join(reasons_sell)})"
    elif buy_score > sell_score:
        status = f"Bullish ({atm} CE)" if is_index else "Weak Bullish (Wait)"
        score_str = f"{buy_score}/7"
    elif sell_score > buy_score:
        status = f"Bearish ({atm} PE)" if is_index else "Weak Bearish (Wait)"
        score_str = f"{sell_score}/7"
    else:
        status = "SIDEWAYS / WAIT"
        score_str = "Neutral"

    return {
        "ema9": ema9, "ema20": ema20, "vwap": vwap, "rsi": rsi, "adx": adx,
        "e9_v": e9_v, "e20_v": e20_v, "vwap_v": vwap_v, "r_v": r_v, "adx_v": adx_v,
        "atr_v": atr_v, "atr_sl": atr_sl, "atr_tgt": atr_tgt,
        "orb_high": orb_high, "orb_low": orb_low, "orb_status": orb_status,
        "trend_15m": trend_15m, "vol_ratio": vol_ratio,
        "day_high": day_high, "day_low": day_low, "atm": atm,
        "buy_score": buy_score, "sell_score": sell_score,
        "status": status, "score_str": score_str, "today_df": today_df
    }

@st.cache_data(ttl=86400, show_spinner=False)
def load_angel_scrip_master():
    try:
        url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
        res = requests.get(url, timeout=15)
        df = pd.DataFrame(res.json())
        df = df[df["exch_seg"].isin(["NSE", "BSE", "NFO", "BFO"])]
        return df
    except Exception:
        return pd.DataFrame()

def get_angel_ltp(smart_obj, exchange, symbol, token):
    try:
        clean_token = str(token).split(".")[0].strip()
        if not clean_token or clean_token.lower() == "nan":
            return 0.0
        res = smart_obj.ltpData(str(exchange).strip(), str(symbol).strip(), clean_token)
        if res and res.get("status") and res.get("data"):
            return float(res["data"]["ltp"])
    except Exception:
        pass
    return 0.0

def load_trades():
    cols = [
        "ID", "Time", "Symbol", "Ticker", "Side", "AssetType", "OptType",
        "Mode", "Leverage", "Qty", "Entry", "SpotEntry", "SL", "Target",
        "Status", "Exit", "PnL", "Charges", "NetPnL", "Exchange", "AngelToken"
    ]
    if os.path.exists(TRADES_FILE):
        try:
            df = pd.read_csv(TRADES_FILE, dtype={"AngelToken": str, "Exchange": str})
            for c in cols:
                if c not in df.columns:
                    df[c] = "" if c in ["Exchange", "AngelToken", "OptType"] else (5.0 if c == "Leverage" else 0.0)
            return df[cols]
        except Exception:
            pass
    return pd.DataFrame(columns=cols)

def save_trades(df):
    df.to_csv(TRADES_FILE, index=False)

def estimate_charges(asset_type, side, entry_p, exit_p, qty):
    buy_val = entry_p * qty if side == "BUY" else exit_p * qty
    sell_val = exit_p * qty if side == "BUY" else entry_p * qty
    turnover = buy_val + sell_val
    if asset_type == "OPTION":
        brokerage = 40.0
        stt = sell_val * 0.001
        exch = turnover * 0.00035
        stamp = buy_val * 0.00003
    else:
        brokerage = min(20.0, buy_val * 0.0003) + min(20.0, sell_val * 0.0003)
        stt = sell_val * 0.00025
        exch = turnover * 0.00003
        stamp = buy_val * 0.00003
    sebi = turnover * 0.000001
    gst = 0.18 * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + stamp + sebi + gst, 2)

trades_df = load_trades()
closed_trades = trades_df[trades_df["Status"] == "CLOSED"] if not trades_df.empty else pd.DataFrame()
total_charges = float(pd.to_numeric(closed_trades["Charges"], errors="coerce").fillna(0).sum()) if not closed_trades.empty else 0.0
realized_pnl = float(pd.to_numeric(closed_trades["NetPnL"], errors="coerce").fillna(0).sum()) if not closed_trades.empty else 0.0
open_trades = trades_df[trades_df["Status"] == "OPEN"] if not trades_df.empty else pd.DataFrame()

today_str = datetime.now().strftime("%Y-%m-%d")
today_closed = closed_trades[closed_trades["Time"].astype(str).str.startswith(today_str)] if not closed_trades.empty else pd.DataFrame()
today_net_pnl = float(pd.to_numeric(today_closed["NetPnL"], errors="coerce").fillna(0).sum()) if not today_closed.empty else 0.0

win_rate = 0.0
if not closed_trades.empty:
    pnl_series = pd.to_numeric(closed_trades["NetPnL"], errors="coerce").fillna(0)
    win_rate = (int((pnl_series > 0).sum()) / len(pnl_series)) * 100.0 if len(pnl_series) > 0 else 0.0

used_margin = 0.0
if not open_trades.empty:
    for _, r in open_trades.iterrows():
        lev = float(r["Leverage"]) if pd.notna(r["Leverage"]) and float(r["Leverage"]) > 0 else 1.0
        used_margin += (float(r["Entry"]) * float(r["Qty"])) / lev

available_balance = INITIAL_BALANCE + realized_pnl - used_margin

# --- SIDEBAR ---
with st.sidebar:
    st.header("Angel One Live Login")
    a_api_key = st.text_input("Angel API Key:", value=saved_cfg.get("api_key", ""), type="password", key="a_api")
    a_client_id = st.text_input("Angel Client ID:", value=saved_cfg.get("client_id", ""), key="a_cid")
    a_mpin = st.text_input("Angel 4-Digit MPIN:", value=saved_cfg.get("mpin", ""), type="password", key="a_pin")
    a_totp = st.text_input("TOTP Secret Key:", value=saved_cfg.get("totp", ""), type="password", key="a_totp")

    if st.button("Connect Angel One Live"):
        if a_api_key and a_client_id and a_mpin and a_totp:
            try:
                smart = SmartConnect(api_key=a_api_key.strip())
                totp_code = pyotp.TOTP(a_totp.strip()).now()
                data = smart.generateSession(a_client_id.strip(), a_mpin.strip(), totp_code)
                if data and data.get("status"):
                    st.session_state["smart_obj"] = smart
                    st.session_state["angel_connected"] = True
                    save_config({
                        "api_key": a_api_key.strip(),
                        "client_id": a_client_id.strip(),
                        "mpin": a_mpin.strip(),
                        "totp": a_totp.strip(),
                        "gemini_key": saved_cfg.get("gemini_key", "")
                    })
                    st.success("Angel One Connected & Saved!")
                else:
                    st.error(f"Login Failed: {data.get('message', 'Details check karein')}")
            except Exception as e:
                st.error(f"Error: {e}")
        else:
            st.warning("Saare 4 boxes bharein.")

    angel_on = st.session_state.get("angel_connected", False)
    smart_obj = st.session_state.get("smart_obj", None)
    if angel_on:
        st.success("Live Feed: ACTIVE (3m Closed Candles)")
    else:
        st.info("Live Feed: OFF (Connect button dabayein)")

    st.divider()
    st.header("AI Assistant Setup")
    gemini_key = st.text_input("Gemini API Key:", value=saved_cfg.get("gemini_key", ""), type="password")
    if gemini_key != saved_cfg.get("gemini_key", ""):
        saved_cfg["gemini_key"] = gemini_key.strip()
        save_config(saved_cfg)

    st.divider()
    st.header("Paper Wallet (Net after Charges)")
    st.metric("Available Balance", f"₹{available_balance:,.2f}")
    st.metric("Used Margin (Open)", f"₹{used_margin:,.2f}")
    st.metric("Today's Net P&L", f"₹{today_net_pnl:,.2f}")
    st.metric("Total Net P&L", f"₹{realized_pnl:,.2f}")
    st.metric("Est. Charges Paid", f"₹{total_charges:,.2f}")
    st.metric("Win Rate (Net)", f"{win_rate:.1f}% ({len(closed_trades)} trades)")

    st.divider()
    st.header("Risk & Time Stop")
    max_daily_loss = st.number_input("Daily Max Loss Limit (₹):", min_value=500, value=5000, step=500)
    daily_lock = (today_net_pnl <= -float(max_daily_loss))
    if daily_lock:
        st.error(f"Daily Loss Limit Hit (-₹{max_daily_loss})! Naye trades locked.")

    max_hold_opt = st.number_input("Max Hold Time — Options (min):", min_value=5, value=30, step=5)
    max_hold_spot = st.number_input("Max Hold Time — Spot MIS (min):", min_value=10, value=60, step=10)
    auto_time_exit = st.checkbox("Auto-Exit if trade stuck past Max Time", value=False)
    auto_trail_sl = st.checkbox("Auto-Trail SL to Breakeven (+1% / +8% Opt)", value=True)
    auto_close_sl = st.checkbox("Auto-Exit on SL / Target Hit", value=True)
    auto_sq_off = st.checkbox("Auto Square-Off MIS/OPT after 3:20 PM", value=True)
    auto_refresh = st.checkbox("Auto-Refresh Live P&L (10 sec)", value=False)
    if st.button("Reset Paper Account (₹1,00,000)"):
        if os.path.exists(TRADES_FILE):
            os.remove(TRADES_FILE)
        st.rerun()

# --- ULTRA PRO MARKET SCANNER (Sirf 3 Indices) ---
with st.expander("Ultra Pro Scanner (3m Closed Candles: Nifty 50, Bank Nifty, Sensex)", expanded=True):
    if st.button("Scan Indices Now"):
        with st.spinner("Nifty 50, Bank Nifty aur Sensex scan ho rahe hain..."):
            scan_rows = []
            for name, cfg in symbols.items():
                try:
                    df_s, df_15, src_lbl = get_live_and_15m_data(smart_obj, angel_on, cfg)
                    if df_s.empty or len(df_s) < 25:
                        continue
                    if hasattr(df_s.columns, "levels"):
                        df_s.columns = df_s.columns.get_level_values(0)
                    price = float(df_s["Close"].squeeze().iloc[-1])
                    if angel_on and smart_obj:
                        lp = get_angel_ltp(smart_obj, cfg["exch"], cfg["sym"], cfg["token"])
                        if lp > 0:
                            price = lp
                    sig = analyze_strength(df_s, df_15, price, cfg["is_index"], cfg["step"])
                    scan_rows.append({
                        "Index": name,
                        "Live Price (₹)": round(price, 2),
                        "Signal (3m Closed)": sig["status"],
                        "Score (7)": f"B:{sig['buy_score']} | S:{sig['sell_score']}",
                        "15m Trend": sig["trend_15m"],
                        "ORB": sig["orb_status"],
                        "ADX": round(sig["adx_v"], 1),
                        "ATR SL (₹)": sig["atr_sl"],
                        "ATR TGT (₹)": sig["atr_tgt"],
                    })
                    time.sleep(0.15)
                except Exception:
                    continue
            st.session_state["scan_results"] = scan_rows

    if st.session_state.get("scan_results"):
        st.dataframe(pd.DataFrame(st.session_state["scan_results"]), use_container_width=True, hide_index=True)
    else:
        st.info("Upar 'Scan Indices Now' button dabayein.")

st.divider()

# --- SINGLE CHART & LIVE SIGNAL VIEW ---
col_a, col_b = st.columns([2, 1])
with col_a:
    display_name = st.selectbox("Detail Chart dekhne ke liye Index chunein:", list(symbols.keys()))
with col_b:
    if st.button("Refresh Live Price", use_container_width=True):
        st.rerun()

info = symbols[display_name]
step = info["step"]
raw_data, raw_15, candle_source = get_live_and_15m_data(smart_obj, angel_on, info)
data = raw_data.copy() if not raw_data.empty else pd.DataFrame()
data15 = raw_15.copy() if not raw_15.empty else pd.DataFrame()

current_price = 0.0
atm_strike = 0
cur_sig = None
price_source = candle_source
market_summary = f"Symbol: {display_name}, Data abhi available nahi hai."

if angel_on and smart_obj:
    live_spot = get_angel_ltp(smart_obj, info["exch"], info["sym"], info["token"])
    if live_spot > 0:
        current_price = live_spot
        price_source = f"Angel One LIVE ({candle_source})"

if not data.empty and len(data) >= 25:
    if hasattr(data.columns, "levels"):
        data.columns = data.columns.get_level_values(0)
    if current_price == 0.0:
        current_price = float(data["Close"].squeeze().iloc[-1])

    sig = analyze_strength(data, data15, current_price, info["is_index"], step)
    cur_sig = sig
    atm_strike = sig["atm"]

    plot_df = data.iloc[:-1].copy() if len(data) > 2 else data.copy()
    plot_df["EMA9"] = sig["ema9"]
    plot_df["EMA20"] = sig["ema20"]
    plot_df["VWAP"] = sig["vwap"]

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric(f"{display_name}", f"₹{current_price:,.2f}")
    c2.metric("15m Trend", sig["trend_15m"])
    c3.metric("ORB (9:15-9:30)", sig["orb_status"])
    c4.metric("RSI / ADX", f"{sig['r_v']:.0f} / {sig['adx_v']:.0f}")
    c5.metric("Vol / ATR", f"{sig['vol_ratio']:.1f}x / ₹{sig['atr_v']:.1f}")
    c6.metric("Signal (3m Closed)", sig["status"])

    last_ts = plot_df.index[-1].strftime("%Y-%m-%d %H:%M:%S")
    st.caption(f"Data: {price_source} (Last Closed Candle: {last_ts}) | ORB Range: ₹{sig['orb_low']:,.2f} – ₹{sig['orb_high']:,.2f} | Strength: {sig['score_str']}")

    market_summary = (
        f"Index: {display_name} | LTP: {current_price:.2f} | 15m Trend: {sig['trend_15m']} | "
        f"ORB: {sig['orb_status']} | Signal (3m Closed): {sig['status']} | Score: {sig['score_str']} | "
        f"RSI: {sig['r_v']:.1f} | ADX: {sig['adx_v']:.1f} | VWAP: {sig['vwap_v']:.2f} | "
        f"ATR SL: {sig['atr_sl']} | ATR Target: {sig['atr_tgt']}"
    )

    chart_df = plot_df.tail(50)
    fig = go.Figure()
    fig.add_trace(go.Candlestick(
        x=chart_df.index, open=chart_df["Open"], high=chart_df["High"],
        low=chart_df["Low"], close=chart_df["Close"], name="Price"
    ))
    fig.add_trace(go.Scatter(x=chart_df.index, y=chart_df["EMA9"], mode="lines", name="EMA 9", line=dict(color="blue", width=1.5)))
    fig.add_trace(go.Scatter(x=chart_df.index, y=chart_df["EMA20"], mode="lines", name="EMA 20", line=dict(color="orange", width=1.5)))
    fig.add_trace(go.Scatter(x=chart_df.index, y=chart_df["VWAP"], mode="lines", name="VWAP", line=dict(color="purple", width=1.5, dash="dash")))
    fig.add_hline(y=sig["orb_high"], line_dash="dot", line_color="green", annotation_text="ORB High")
    fig.add_hline(y=sig["orb_low"], line_dash="dot", line_color="red", annotation_text="ORB Low")
    fig.update_layout(height=420, margin=dict(l=10, r=10, t=20, b=10), xaxis_rangeslider_visible=False)
    st.plotly_chart(fig, use_container_width=True)

    # --- OPTION CHAIN SECTION ---
    opt_symbol, opt_token, opt_exch, opt_ltp, opt_lot = "", "", info["opt_exch"], 0.0, info["lot_size"]
    with st.expander("Option Chain Strikes (Real-Time Angel One Price + Lot Size)", expanded=True):
        oc1, oc2, oc3 = st.columns(3)
        with oc1:
            opt_type = st.radio("Option Type:", ["CE", "PE"], horizontal=True)
        with oc2:
            strikes = [atm_strike + i * step for i in range(-5, 6)]
            chosen_strike = st.selectbox(f"Strike chunein (ATM = {atm_strike}):", strikes, index=5)
        with oc3:
            manual_strike = st.number_input("Ya Manual Strike (0 = List wala):", value=0, step=step)

        final_strike = int(manual_strike) if manual_strike > 0 else int(chosen_strike)
        if angel_on and smart_obj:
            sm = load_angel_scrip_master()
            if not sm.empty:
                sub = sm[
                    (sm["name"] == info["opt_name"]) &
                    (sm["exch_seg"] == info["opt_exch"]) &
                    (sm["instrumenttype"] == "OPTIDX") &
                    (sm["symbol"].str.endswith(opt_type))
                ].copy()
                if not sub.empty:
                    sub["strike_val"] = pd.to_numeric(sub["strike"], errors="coerce") / 100.0
                    sub["exp_dt"] = pd.to_datetime(sub["expiry"], format="%d%b%Y", errors="coerce")
                    sub = sub[(sub["exp_dt"] >= pd.Timestamp.now().normalize()) & (sub["strike_val"].round() == final_strike)]
                    sub.sort_values("exp_dt", inplace=True)
                    if not sub.empty:
                        row = sub.iloc[0]
                        opt_symbol = str(row["symbol"])
                        opt_token = str(row["token"])
                        opt_exch = str(row["exch_seg"])
                        opt_lot = int(float(row["lotsize"]))
                        opt_ltp = get_angel_ltp(smart_obj, opt_exch, opt_symbol, opt_token)
                        st.success(f"LIVE Option: {opt_symbol} (Expiry: {row['expiry']}) | Lot Size: {opt_lot} | Market Price: ₹{opt_ltp:.2f}")
        else:
            st.info("Live option price dekhne ke liye Angel One connect karein.")

    st.divider()

    # --- LIVE PAPER TRADING SIMULATOR ---
    st.subheader("Live Paper Trading Simulator (Sync Live Price + Real Lot Size)")
    if daily_lock:
        st.error(f"Daily Max Loss Limit (-₹{max_daily_loss}) hit! Aaj ke liye naye trades band hain.")
    else:
        trade_choice = st.radio(
            "Kis cheez mein Paper Trade karna hai?",
            [f"Option Strike ({display_name} {final_strike} {opt_type})", f"Spot ({display_name})"],
            horizontal=True
        )
        is_opt = trade_choice.startswith("Option Strike")
        ref_ltp = opt_ltp if (is_opt and opt_ltp > 0) else (current_price if not is_opt else 0.0)
        lot_use = opt_lot if is_opt else info["lot_size"]
        sym_use = opt_symbol if (is_opt and opt_symbol) else info["sym"]
        tok_use = opt_token if (is_opt and opt_token) else info["token"]
        exc_use = opt_exch if is_opt else info["exch"]

        # SYNC VERSION & AUTO-SYNC FIX: Dynamic key se box hamesha naya Live LTP lega
        if "sync_ver" not in st.session_state:
            st.session_state["sync_ver"] = 0

        if "last_sym" not in st.session_state or st.session_state["last_sym"] != sym_use:
            st.session_state["last_sym"] = sym_use
            base_p = ref_ltp if ref_ltp > 0 else current_price
            st.session_state["sim_entry"] = round(base_p, 2)
            st.session_state["sim_sl"] = round(base_p * (0.90 if is_opt else 0.995), 2)
            st.session_state["sim_tgt"] = round(base_p * (1.20 if is_opt else 1.01), 2)
            st.session_state["sync_ver"] += 1

        if st.button("Sync Live Price & Auto SL/Target"):
            base_p = ref_ltp if ref_ltp > 0 else current_price
            st.session_state["sim_entry"] = round(base_p, 2)
            st.session_state["sim_sl"] = round(base_p * (0.90 if is_opt else 0.995), 2)
            st.session_state["sim_tgt"] = round(base_p * (1.20 if is_opt else 1.01), 2)
            st.session_state["sync_ver"] += 1

        sv = st.session_state["sync_ver"]
        pc1, pc2, pc3, pc4, pc5 = st.columns(5)
        with pc1:
            box_entry = st.number_input(
                "Option Premium Price (₹):" if is_opt else "Entry Price (₹):",
                value=float(st.session_state["sim_entry"]),
                step=0.5,
                key=f"entry_{sym_use}_{sv}"
            )
        with pc2:
            lots = st.number_input(f"Lots (1 Lot = {lot_use}):", min_value=1, value=1, step=1)
        with pc3:
            sl_in = st.number_input(
                "Stop Loss (ATR/Auto):",
                value=float(st.session_state["sim_sl"]),
                step=0.5,
                key=f"sl_{sym_use}_{sv}"
            )
        with pc4:
            tgt_in = st.number_input(
                "Target (ATR/Auto):",
                value=float(st.session_state["sim_tgt"]),
                step=0.5,
                key=f"tgt_{sym_use}_{sv}"
            )
        with pc5:
            qty = int(lots * lot_use)
            st.write(f"**Qty:** {lots} Lot × {lot_use} = **{qty}**")
            st.write(f"**Box Entry:** ₹{box_entry:.2f}")
            st.write(f"**Live LTP:** ₹{ref_ltp:.2f}")
            st.write(f"**Margin:** ₹{box_entry * qty:,.2f}")
            st.write(f"**Est. Charges:** ~₹{estimate_charges('OPTION' if is_opt else 'SPOT', 'BUY', box_entry, box_entry, qty):.2f}")

        b1, b2 = st.columns(2)
        with b1:
            if st.button(f"BUY {sym_use} ({qty} Qty)", use_container_width=True):
                new_r = {
                    "ID": f"T{int(time.time())}", "Time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "Symbol": sym_use, "Ticker": info["yf"], "Side": "BUY",
                    "AssetType": "OPTION" if is_opt else "SPOT", "OptType": opt_type if is_opt else "",
                    "Mode": "OPT" if is_opt else "MIS", "Leverage": 1.0 if is_opt else 5.0,
                    "Qty": qty, "Entry": round(box_entry, 2), "SpotEntry": round(current_price, 2),
                    "SL": round(sl_in, 2), "Target": round(tgt_in, 2),
                    "Status": "OPEN", "Exit": 0.0, "PnL": 0.0, "Charges": 0.0, "NetPnL": 0.0,
                    "Exchange": exc_use, "AngelToken": tok_use
                }
                trades_df = pd.concat([trades_df, pd.DataFrame([new_r])], ignore_index=True)
                save_trades(trades_df)
                st.success(f"BUY Order Placed: {sym_use} @ ₹{box_entry:.2f}")
                st.rerun()
        with b2:
            if st.button(f"SELL (Short) {sym_use} ({qty} Qty)", use_container_width=True):
                new_r = {
                    "ID": f"T{int(time.time())}", "Time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "Symbol": sym_use, "Ticker": info["yf"], "Side": "SELL",
                    "AssetType": "OPTION" if is_opt else "SPOT", "OptType": opt_type if is_opt else "",
                    "Mode": "OPT" if is_opt else "MIS", "Leverage": 1.0 if is_opt else 5.0,
                    "Qty": qty, "Entry": round(box_entry, 2), "SpotEntry": round(current_price, 2),
                    "SL": round(sl_in, 2), "Target": round(tgt_in, 2),
                    "Status": "OPEN", "Exit": 0.0, "PnL": 0.0, "Charges": 0.0, "NetPnL": 0.0,
                    "Exchange": exc_use, "AngelToken": tok_use
                }
                trades_df = pd.concat([trades_df, pd.DataFrame([new_r])], ignore_index=True)
                save_trades(trades_df)
                st.success(f"SELL Order Placed: {sym_use} @ ₹{box_entry:.2f}")
                st.rerun()

    # Open Positions display & Auto Exit
    if not open_trades.empty:
        st.subheader("Active Open Positions")
        now_t = datetime.now()
        is_sq_time = (now_t.hour > 15) or (now_t.hour == 15 and now_t.minute >= 20)
        for idx, r in open_trades.iterrows():
            cur_p = get_angel_ltp(smart_obj, r["Exchange"], r["Symbol"], r["AngelToken"]) if (angel_on and smart_obj) else float(r["Entry"])
            if cur_p == 0.0:
                cur_p = float(r["Entry"])
            ent = float(r["Entry"])
            qty_r = int(r["Qty"])
            gross = (cur_p - ent) * qty_r if r["Side"] == "BUY" else (ent - cur_p) * qty_r
            chg = estimate_charges(r["AssetType"], r["Side"], ent, cur_p, qty_r)
            net_p = gross - chg
            try:
                held_min = (now_t - datetime.strptime(str(r["Time"]), "%Y-%m-%d %H:%M:%S")).total_seconds() / 60.0
            except Exception:
                held_min = 0.0
            lim_m = max_hold_opt if r["AssetType"] == "OPTION" else max_hold_spot

            al = check_live_exit_alert(
                r["Side"], r["AssetType"], r["OptType"], ent, cur_p, float(r["SL"]), float(r["Target"]),
                held_min, lim_m, net_p, sig["e9_v"], sig["e20_v"], sig["vwap_v"], sig["adx_v"], current_price
            )

            close_now = False
            if auto_close_sl and float(r["SL"]) > 0 and ((r["Side"] == "BUY" and cur_p <= float(r["SL"])) or (r["Side"] == "SELL" and cur_p >= float(r["SL"]))):
                close_now = True
            elif auto_close_sl and float(r["Target"]) > 0 and ((r["Side"] == "BUY" and cur_p >= float(r["Target"])) or (r["Side"] == "SELL" and cur_p <= float(r["Target"]))):
                close_now = True
            elif auto_time_exit and held_min >= lim_m:
                close_now = True
            elif auto_sq_off and is_sq_time:
                close_now = True

            if close_now:
                trades_df.loc[idx, "Status"] = "CLOSED"
                trades_df.loc[idx, "Exit"] = round(cur_p, 2)
                trades_df.loc[idx, "PnL"] = round(gross, 2)
                trades_df.loc[idx, "Charges"] = round(chg, 2)
                trades_df.loc[idx, "NetPnL"] = round(net_p, 2)
                save_trades(trades_df)
                st.rerun()
            else:
                cols = st.columns([2, 1, 1, 1, 1, 1])
                cols[0].write(f"**{r['Symbol']}** ({r['Side']} {qty_r})")
                cols[1].write(f"Entry: ₹{ent:.2f}")
                cols[2].write(f"LTP: ₹{cur_p:.2f}")
                cols[3].write(f"SL/Tgt: {float(r['SL']):.1f}/{float(r['Target']):.1f}")
                cols[4].write(f"Net: **₹{net_p:,.2f}** ({int(held_min)}m)")
                if cols[5].button("Exit", key=f"ex_{idx}"):
                    trades_df.loc[idx, "Status"] = "CLOSED"
                    trades_df.loc[idx, "Exit"] = round(cur_p, 2)
                    trades_df.loc[idx, "PnL"] = round(gross, 2)
                    trades_df.loc[idx, "Charges"] = round(chg, 2)
                    trades_df.loc[idx, "NetPnL"] = round(net_p, 2)
                    save_trades(trades_df)
                    st.rerun()
                for a in al:
                    st.warning(a)

    with st.expander(f"Closed Trade History & Summary (Net P&L: ₹{realized_pnl:,.2f} | Charges: ₹{total_charges:,.2f} | Win Rate: {win_rate:.1f}%)"):
        st.dataframe(closed_trades, use_container_width=True, hide_index=True)

    st.divider()

    # --- AI CHART ASSISTANT ---
    st.subheader("AI Chart Assistant se Baat Karein")
    if "ai_msgs" not in st.session_state:
        st.session_state["ai_msgs"] = []
    for m in st.session_state["ai_msgs"]:
        with st.chat_message(m["role"]):
            st.write(m["content"])

    user_q = st.chat_input("Yahan likh kar poochein... (jaise: Abhi entry lena sahi hai kya?)")
    if user_q:
        st.session_state["ai_msgs"].append({"role": "user", "content": user_q})
        with st.chat_message("user"):
            st.write(user_q)
        g_key = saved_cfg.get("gemini_key", "")
        if g_key:
            try:
                client = genai.Client(api_key=g_key)
                prompt = f"Live Market Data: {market_summary}\nUser Question: {user_q}\nShort, practical Hinglish mein jawab dein aur risk zaroor batayein."
                resp = client.models.generate_content(model="gemini-3.5-flash-lite", contents=prompt)
                ans = resp.text
            except Exception as e:
                ans = f"AI Error: {e}"
        else:
            ans = "Left sidebar mein Gemini API Key daalein."
        st.session_state["ai_msgs"].append({"role": "assistant", "content": ans})
        with st.chat_message("assistant"):
            st.write(ans)

    if auto_refresh and not open_trades.empty:
        time.sleep(10)
        st.rerun()
else:
    st.info("Data load ho raha hai ya Angel One Live Login check karein.")
