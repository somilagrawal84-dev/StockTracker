import streamlit as st
import pandas as pd
import yfinance as yf
import time
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from datetime import datetime, date

# --- 0. LOGIN SYSTEM ---
def check_login():
    """Simple login system using Streamlit Secrets."""
    if "authenticated" not in st.session_state:
        st.session_state.authenticated = False

    if st.session_state.authenticated:
        return True

    st.title("🔒 NSE Tracker Login")
    
    # Simple form for login
    with st.form("login_form"):
        user = st.text_input("Username")
        pwd = st.text_input("Password", type="password")
        submit = st.form_submit_button("Login")

        if submit:
            # Check against the password stored in Secrets
            # We assume username is 'admin', you can change this if you want
            if user.lower() == "admin" and pwd == st.secrets["app_password"]:
                st.session_state.authenticated = True
                st.success("Login successful!")
                time.sleep(0.5)
                st.rerun()
            else:
                st.error("Incorrect Username or Password")
    
    return False

# --- APP CONFIG ---
st.set_page_config(page_title="NSE Tracker (Cloud)", layout="wide")

# *** STOP APP IF NOT LOGGED IN ***
if not check_login():
    st.stop()  # This halts the app here so no data is loaded until login

# --- 1. CONFIG & AUTH ---
SCOPE = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
SHEET_NAME = "Stock_Tracker_DB"

def connect_db():
    try:
        creds_dict = dict(st.secrets["gcp_service_account"])
        creds = ServiceAccountCredentials.from_json_keyfile_dict(creds_dict, SCOPE)
        client = gspread.authorize(creds)
        sheet = client.open(SHEET_NAME).sheet1
        return sheet
    except Exception as e:
        st.error(f"Connection Error: {e}")
        st.stop()

def get_data(sheet):
    try:
        data = sheet.get_all_records()
        df = pd.DataFrame(data)
        if "ID" not in df.columns:
            cols = ["ID", "Stock Name", "Qty", "Entry Price", "Stop Loss", "Target", 
                    "Booked Price", "Booked Date", "Booked By", "Suggested By", 
                    "Entry Taken By", "Status", "Entry Date"]
            if len(data) == 0:
                sheet.append_row(cols)
                return pd.DataFrame(columns=cols)
        return df
    except Exception as e:
        st.error(f"Read Error: {e}")
        return pd.DataFrame()

def get_live_price(ticker):
    try:
        full_ticker = ticker if ticker.endswith(".NS") else f"{ticker}.NS"
        stock = yf.Ticker(full_ticker)
        hist = stock.history(period="1d")
        return round(float(hist['Close'].iloc[-1]), 2) if not hist.empty else 0.00
    except:
        return 0.00

# --- 2. GLOBAL STYLING ---
def apply_row_style(row):
    if row["Status"] == "Done":
        try:
            pl_val = float(str(row["P/L"]).replace(',', ''))
            color = '#1e7e34' if pl_val >= 0 else '#bd2130'
            return [f'background-color: {color}; color: white; font-size: 11px'] * len(row)
        except:
            return ['font-size: 11px'] * len(row)
    return ['font-size: 11px'] * len(row)

# --- 3. HELPER: MAX CAPITAL ---
def calculate_max_capital(trades_df):
    events = []
    for _, row in trades_df.iterrows():
        try:
            e_date = datetime.strptime(str(row["Entry Date"]), "%Y-%m-%d").date()
            b_str = str(row["Booked Date"]).split(" ")[0]
            b_date = datetime.strptime(b_str, "%Y-%m-%d").date()
            amt = float(str(row["Invested Amt"]).replace(',', ''))
            events.append((e_date, 0, amt))
            events.append((b_date, 1, -amt))
        except:
            continue
    events.sort(key=lambda x: (x[0], x[1]))
    max_cap = 0.0
    current_cap = 0.0
    for _, _, val in events:
        current_cap += val
        if current_cap > max_cap:
            max_cap = current_cap
    return max_cap

# --- 4. DATA LOADING ---
st.markdown("""<style>.block-container { padding-top: 1rem; } .stDataFrame { font-size: 11px; }</style>""", unsafe_allow_html=True)

# Connect to Sheet
sheet = connect_db()
df = get_data(sheet)

if "last_sync" not in st.session_state:
    st.session_state.last_sync = time.time()

# --- 5. CALCULATION LOGIC ---
elapsed = time.time() - st.session_state.last_sync
rem = max(0, int(120 - elapsed))

if not df.empty and "Stock Name" in df.columns:
    # Ensure numeric columns
    num_cols = ["Qty", "Entry Price", "Stop Loss", "Target", "Booked Price"]
    for c in num_cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors='coerce').fillna(0)

    prices = []
    days_held_list = []

    for _, r in df.iterrows():
        # Price
        if r["Status"] == "Active":
            prices.append(get_live_price(str(r["Stock Name"])))
        else:
            prices.append(float(r["Booked Price"]))
        
        # Days
        if r["Status"] == "Done" and pd.notnull(r["Entry Date"]) and pd.notnull(r["Booked Date"]):
            try:
                e_date = datetime.strptime(str(r["Entry Date"]), "%Y-%m-%d").date()
                b_str = str(r["Booked Date"]).split(" ")[0]
                b_date = datetime.strptime(b_str, "%Y-%m-%d").date()
                days_held_list.append((b_date - e_date).days)
            except:
                days_held_list.append(0)
        else:
            days_held_list.append(0)

    df_calc = df.copy()
    df_calc.insert(2, "Current Price", prices)
    df_calc["Invested Amt"] = df_calc["Qty"] * df_calc["Entry Price"]
    df_calc["P/L"] = (df_calc["Current Price"] - df_calc["Entry Price"]) * df_calc["Qty"]
    
    df_calc["Profit %"] = df_calc.apply(
        lambda row: (row["P/L"] / row["Invested Amt"] * 100) if row["Invested Amt"] > 0 else 0.0, axis=1
    )
    df_calc["Days Held"] = days_held_list

    # XIRR
    xirr_list = []
    for _, row in df_calc.iterrows():
        if row["Status"] == "Done":
            try:
                days = row["Days Held"]
                d_calc = 1 if days <= 0 else days
                entry_p = float(row["Entry Price"])
                exit_p = float(row["Booked Price"])
                if entry_p > 0:
                    cagr = ((exit_p / entry_p) ** (365.0 / d_calc)) - 1
                    xirr_list.append(cagr * 100)
                else:
                    xirr_list.append(0.0)
            except:
                xirr_list.append(0.0)
        else:
            xirr_list.append(0.0)
    df_calc["XIRR %"] = xirr_list

    # Formatting
    df_styled = df_calc.copy()
    for col in ["Entry Price", "Stop Loss", "Target", "Current Price", "Invested Amt", "P/L", "Booked Price"]:
        df_styled[col] = df_styled[col].apply(lambda x: "{:.2f}".format(x))
    df_styled["Profit %"] = df_styled["Profit %"].apply(lambda x: "{:.2f}%".format(x))
    df_styled["XIRR %"] = df_styled["XIRR %"].apply(lambda x: "{:.2f}%".format(x))

    desired_order = ["ID", "Stock Name", "Status", "Suggested By", "Entry Taken By", "Entry Date", 
                     "Qty", "Entry Price", "Invested Amt", "Current Price", "Stop Loss", "Target", 
                     "P/L", "Profit %", "XIRR %", "Days Held", "Booked Price", "Booked By", "Booked Date"]
    final_cols = [c for c in desired_order if c in df_styled.columns]
    df_styled = df_styled[final_cols]
else:
    df_calc = pd.DataFrame()
    df_styled = pd.DataFrame()

# --- 6. NAVIGATION ---
with st.sidebar:
    st.title("Cloud Tracker")
    page = st.radio("Go To:", ["📊 Dashboard", "👥 Individual Performance", "📅 Monthly Performance"])
    
    # Add Logout Button
    if st.button("Logout"):
        st.session_state.authenticated = False
        st.rerun()

# --- 7. PAGE 1: DASHBOARD ---
if page == "📊 Dashboard":
    c1, c2 = st.columns([5,1])
    c1.subheader("Live Market Portfolio (Google Sheets)")
    if c2.button(f"Sync ({rem}s)"):
        st.session_state.last_sync = time.time()
        st.rerun()

    # --- SIDEBAR ACTIONS ---
    with st.sidebar:
        st.write("---")
        st.header("Actions")
        
        # ADD TRADE
        with st.expander("➕ New Trade"):
            with st.form("add"):
                n = st.text_input("Sym").upper()
                entry_dt = st.date_input("Entry Date", value=date.today())
                q = st.number_input("Qty", 1)
                e = st.number_input("Ent", 0.0)
                sl = st.number_input("SL", 0.0)
                tg = st.number_input("Tgt", 0.0)
                sug = st.selectbox("Sug By", ["AJ", "SA", "NS"])
                tk = st.selectbox("Taken By", ["AJ", "SA", "NS"])
                
                if st.form_submit_button("Submit"):
                    new_id = int(time.time())
                    row_data = [new_id, n, q, e, sl, tg, "", "", "", sug, tk, "Active", str(entry_dt)]
                    sheet.append_row(row_data)
                    st.success("Trade Added!")
                    time.sleep(1)
                    st.rerun()

        # BOOK PROFIT
        if not df.empty:
            with st.expander("✅ Book Profit"):
                act = df[df["Status"] == "Active"]
                if not act.empty:
                    opts = {f"{r['Stock Name']} (ID:{r['ID']})": r['ID'] for _, r in act.iterrows()}
                    sel_label = st.selectbox("Select", list(opts.keys()))
                    sel_id = opts[sel_label]
                    
                    p_b = st.number_input("Book Price", 0.0)
                    b_b = st.selectbox("Booked By", ["AJ", "SA", "NS"])
                    
                    if st.button("Confirm"):
                        cell = sheet.find(str(sel_id))
                        r_idx = cell.row
                        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                        sheet.update_cell(r_idx, 7, p_b)      
                        sheet.update_cell(r_idx, 8, now_str)  
                        sheet.update_cell(r_idx, 9, b_b)      
                        sheet.update_cell(r_idx, 12, "Done")  
                        st.success("Booked!")
                        time.sleep(1)
                        st.rerun()
                else:
                    st.info("No active trades")

            with st.expander("🗑️ Delete"):
                del_opts = {f"{r['Stock Name']} (ID:{r['ID']})": r['ID'] for _, r in df.iterrows()}
                d_lbl = st.selectbox("Del Trade", list(del_opts.keys()))
                d_id = del_opts[d_lbl]
                if st.button("Delete"):
                    cell = sheet.find(str(d_id))
                    sheet.delete_rows(cell.row)
                    st.success("Deleted!")
                    time.sleep(1)
                    st.rerun()

    # --- MAIN VIEW LOGIC ---
    if not df_calc.empty:
        st.sidebar.header("Filters")
        fs = st.sidebar.multiselect("Status", ["Active", "Done"], ["Active"])
        ft = st.sidebar.multiselect("Taken By", ["AJ", "SA", "NS"], ["AJ", "SA", "NS"])
        
        st.markdown("### 💰 Capital Exposure (Active Trades)")
        active_mask = (df_calc["Status"] == "Active") & (df_calc["Entry Taken By"].isin(ft))
        active_data = df_calc[active_mask]
        met_cols = st.columns(3)
        takers = ["AJ", "SA", "NS"]
        for i, taker in enumerate(takers):
            cap_used = active_data[active_data["Entry Taken By"] == taker]["Invested Amt"].sum()
            val_str = f"₹{cap_used:,.0f}"
            if cap_used > 0:
                met_cols[i].metric(f"{taker} Active Capital", val_str)
            else:
                met_cols[i].markdown(f"**{taker} Active:** <span style='color:gray'>₹0</span>", unsafe_allow_html=True)
        st.write("---")
        view = df_styled[df_styled["Status"].isin(fs) & df_styled["Entry Taken By"].isin(ft)]
        st.dataframe(view.style.apply(apply_row_style, axis=1), use_container_width=True, height=500)
    else:
        st.info("No data available.")

# --- 8. PAGE 2: INDIVIDUAL PERFORMANCE ---
elif page == "👥 Individual Performance":
    st.title("Performance by Individual (Taker)")
    st.write("Tables below show trades **Executed By** AJ, SA, and NS.")
    selected_strategies = st.multiselect("Filter by Suggested By:", ["AJ", "SA", "NS"], default=["AJ", "SA", "NS"])
    takers_list = ["AJ", "SA", "NS"]

    if not df_calc.empty:
        for taker in takers_list:
            subset = df_styled[(df_styled["Entry Taken By"] == taker) & (df_styled["Status"] == "Done") & (df_styled["Suggested By"].isin(selected_strategies))]
            subset_calc = df_calc[(df_calc["Entry Taken By"] == taker) & (df_calc["Status"] == "Done") & (df_calc["Suggested By"].isin(selected_strategies))]

            st.markdown(f"### 👤 Executed By: {taker}")
            if not subset.empty:
                pl_sum = subset_calc["P/L"].sum()
                total_invested = subset_calc["Invested Amt"].sum()
                roi_percent = (pl_sum / total_invested * 100) if total_invested > 0 else 0.0
                pl_color = "green" if pl_sum >= 0 else "red"
                m1, m2 = st.columns([2, 4])
                with m1:
                    st.markdown(f"**Net Profit:** <span style='color:{pl_color}'>₹{pl_sum:,.2f}</span>", unsafe_allow_html=True)
                with m2:
                    st.markdown(f"**ROI:** <span style='color:{pl_color}'>{roi_percent:.2f}%</span>", unsafe_allow_html=True)
                st.dataframe(subset.style.apply(apply_row_style, axis=1), use_container_width=True)
            else:
                st.info(f"No completed trades found for {taker}.")
            st.write("---")
    else:
        st.warning("No data found.")

# --- 9. PAGE 3: MONTHLY PERFORMANCE ---
elif page == "📅 Monthly Performance":
    st.title("Monthly / Range Performance")

    if df_calc.empty:
        st.warning("No data available.")
    else:
        # Date Filter Inputs
        c1, c2 = st.columns(2)
        with c1:
            today = date.today()
            first_day = today.replace(day=1)
            start_d = st.date_input("Start Date", value=first_day)
        with c2:
            end_d = st.date_input("End Date", value=today)

        # Filter Logic based on Date Range
        mask = []
        for _, row in df_calc.iterrows():
            if row["Status"] == "Done" and pd.notnull(row["Booked Date"]):
                try:
                    b_str = str(row["Booked Date"]).split(" ")[0]
                    row_date = datetime.strptime(b_str, "%Y-%m-%d").date()
                    if start_d <= row_date <= end_d:
                        mask.append(True)
                    else:
                        mask.append(False)
                except:
                    mask.append(False)
            else:
                mask.append(False)

        range_df_styled = df_styled[mask]
        range_df_calc = df_calc[mask]

        st.write("---")

        if not range_df_styled.empty:
            takers_list = ["AJ", "SA", "NS"]

            for taker in takers_list:
                taker_subset = range_df_styled[range_df_styled["Entry Taken By"] == taker]
                taker_calc = range_df_calc[range_df_calc["Entry Taken By"] == taker]

                st.markdown(f"### 👤 Executed By: {taker}")

                if not taker_subset.empty:
                    # --- EXISTING METRICS ---
                    total_trades = len(taker_subset)
                    total_pl = taker_calc["P/L"].sum()
                    total_inv = taker_calc["Invested Amt"].sum()
                    range_roi = (total_pl / total_inv * 100) if total_inv > 0 else 0.0
                    avg_days = taker_calc["Days Held"].mean()
                    max_cap_used = calculate_max_capital(taker_calc)
                    
                    # --- NEW METRICS (Avg P/L & Win %) ---
                    avg_pl = taker_calc["P/L"].mean() if total_trades > 0 else 0.0
                    
                    # Count Winning Trades (P/L > 0)
                    win_count = len(taker_calc[taker_calc["P/L"] > 0])
                    win_rate = (win_count / total_trades * 100) if total_trades > 0 else 0.0

                    # Formatting Colors
                    pl_color = "green" if total_pl >= 0 else "red"
                    avg_pl_color = "green" if avg_pl >= 0 else "red"
                    win_color = "green" if win_rate >= 50 else "orange" # Orange if below 50%

                    # Layout Metrics (7 Columns now)
                    mc1, mc2, mc3, mc4, mc5, mc6, mc7 = st.columns(7)
                    
                    mc1.metric("Total Trades", total_trades)
                    
                    mc2.markdown(f"**Win Rate:** <span style='color:{win_color}; font-size: 18px'>{win_rate:.1f}%</span>", unsafe_allow_html=True)
                    
                    mc3.markdown(f"**Avg P/L:** <span style='color:{avg_pl_color}; font-size: 18px'>₹{avg_pl:,.0f}</span>", unsafe_allow_html=True)

                    mc4.markdown(
                        f"**Net Profit:** <span style='color:{pl_color}; font-size: 18px'>₹{total_pl:,.0f}</span>",
                        unsafe_allow_html=True)
                        
                    mc5.markdown(f"**ROI:** <span style='color:{pl_color}; font-size: 18px'>{range_roi:.2f}%</span>",
                                 unsafe_allow_html=True)
                                 
                    mc6.metric("Max Capital", f"₹{max_cap_used:,.0f}")
                    mc7.metric("Avg Days", f"{int(avg_days)}")

                    st.dataframe(taker_subset.style.apply(apply_row_style, axis=1), use_container_width=True)
                else:
                    st.info(f"No trades closed by {taker} in this date range.")

                st.write("---")

        else:
            st.info("No closed trades found in this date range.")

