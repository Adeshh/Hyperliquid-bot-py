import os
from dotenv import load_dotenv
from eth_account import Account
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange

# Minimal, high-signal debug script

def short(addr: str) -> str:
    return f"{addr[:6]}...{addr[-4:]}" if addr else "-"

def main():
    load_dotenv()
    API_URL = "https://api.hyperliquid-testnet.xyz"
    acct = os.getenv("HL_ACCOUNT_ADDRESS", "")
    pk = os.getenv("HL_SECRET_KEY", "")
    main_acct = os.getenv("HL_MAIN_ACCOUNT_ADDRESS", "") or acct

    if not acct or not pk:
        print("ERR missing HL_ACCOUNT_ADDRESS or HL_SECRET_KEY in .env")
        return

    wallet = Account.from_key(pk)
    print(f"api={API_URL} wallet={short(wallet.address)} match={wallet.address.lower()==acct.lower()}")

    try:
        info = Info(API_URL, skip_ws=True)
        _ = Exchange(wallet=wallet, base_url=API_URL)

        # Balance snapshot (main account if provided)
        st = info.user_state(main_acct)
        ms = st.get("marginSummary", {}) if isinstance(st, dict) else {}
        eq = ms.get("accountValue", "0")
        wd = st.get("withdrawable", "0") if isinstance(st, dict) else "0"
        print(f"equity={eq} withdrawable={wd} address={short(main_acct)}")

        # ETH top of book
        l2 = info.l2_snapshot("ETH")
        bid = float(l2["levels"][0][0]["px"]) if l2.get("levels") and l2["levels"][0] else None
        ask = float(l2["levels"][1][0]["px"]) if l2.get("levels") and l2["levels"][1] else None
        if bid and ask:
            mid = (bid + ask) / 2.0
            print(f"ETH bid={bid} ask={ask} mid={round(mid,2)}")
        else:
            print("ETH book unavailable")

    except Exception as e:
        print(f"ERR {e}")

if __name__ == "__main__":
    main()