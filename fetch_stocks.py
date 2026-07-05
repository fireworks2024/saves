"""
拉取 A 股全量股票列表
自动检测网络环境，三重降级：requests → curl → datacenter API
用法:  cd Z:/bzjz/stock-calendar && python fetch_stocks.py
"""
import os, subprocess, json
for k in ['HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy']:
    os.environ.pop(k, None)

from database import init_db, SessionLocal
from models import Stock, User

PUSH2_URL = "https://push2.eastmoney.com/api/qt/clist/get"
PUSH2_PARAMS = "pn=1&pz=10000&po=1&np=1&ut=bd1d9ddb04089700cf9c27f6f7426281&fltt=2&invt=2&fid=f3&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
DC_API = "https://datacenter.eastmoney.com/api/data/v1/get"
DC_PARAMS = "reportName=RPT_LICO_FN_CPD&columns=SECUCODE,SECURITY_NAME_ABBR&pageNumber={}&pageSize=5000&sortTypes=-1&sortColumns=NOTICE_DATE"
_STOCK_MKT = {'.SZ':'SZ', '.SH':'SH', '.BJ':'BJ'}

def fetch_via_requests():
    import requests
    s = requests.Session()
    s.trust_env = False
    resp = s.get(PUSH2_URL + "&" + PUSH2_PARAMS, timeout=30,
                 headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
    return resp.json()

def fetch_via_curl():
    raw = subprocess.run(
        ["curl", "--noproxy", "*", "-s",
         "-H", "User-Agent: Mozilla/5.0",
         "-H", "Referer: https://quote.eastmoney.com/",
         PUSH2_URL + "&" + PUSH2_PARAMS],
        capture_output=True, text=True, timeout=30
    ).stdout
    return json.loads(raw)

def fetch_via_datacenter():
    """方式三：datacenter API 逐页爬取（慢但兼容所有网络）"""
    seen = set()
    for page in range(1, 200):
        raw = subprocess.run(
            ["curl", "--noproxy", "*", "-s", DC_API + "?" + DC_PARAMS.format(page)],
            capture_output=True, text=True, timeout=30
        ).stdout
        try:
            items = json.loads(raw)["result"]["data"]
        except:
            break
        for item in items:
            code = item["SECUCODE"]
            for suffix, mkt in _STOCK_MKT.items():
                if suffix in code:
                    seen.add((code.replace(suffix, ""), item["SECURITY_NAME_ABBR"], mkt))
                    break
        if page % 20 == 0:
            print(f"   已爬取 {page} 页, 累计 {len(seen)} 只...")
    return [{"f12": s[0], "f14": s[1], "f13": 0 if s[2]=="SZ" else 1} for s in seen]

# ── 主流程 ──
print("正在拉取 A 股全量数据...")
data, source = None, ""

for name, fn in [("requests 直连", fetch_via_requests), ("curl --noproxy", fetch_via_curl),
                  ("datacenter API(慢)", fetch_via_datacenter)]:
    if data: break
    try:
        print(f"→ 尝试 {name}...")
        result = fn()
        if isinstance(result, list):
            items = result
            total = len(items)
        else:
            items = result.get("data", {}).get("diff", [])
            total = result.get("data", {}).get("total", len(items))
        if items:
            data = {"total": total, "diff": items}
            source = name
    except Exception as e:
        print(f"  {name} 失败: {e}")

if not data:
    print("\n❌ 所有方式均无法连接 East Money API")
    print("   请检查网络后重试，或手动导入股票数据")
    exit(1)

total = data["total"]
items = data["diff"]
print(f"\n✓ {source} 成功! 共获取 {total} 只")

# ── 入库 ──
init_db()
db = SessionLocal()
user = db.query(User).first()
if not user:
    user = User(username="default", default_currency="CNY")
    db.add(user); db.commit()

old = db.query(Stock).filter(Stock.is_active == False).count()
db.query(Stock).filter(Stock.is_active == False).delete()
db.commit()

added = sh = sz = 0
for item in items:
    code = item["f12"]
    name = item["f14"]
    mkt_code = item.get("f13", -1)
    if mkt_code == 1:
        market = "SH"; sh += 1
    elif mkt_code == 0:
        market = "SZ"; sz += 1
    else:
        continue
    db.add(Stock(user_id=user.id, symbol=code, name=name,
                 market=market, currency="CNY", is_active=False))
    added += 1

db.commit()
total_stocks = db.query(Stock).filter(Stock.user_id == user.id).count()
active = db.query(Stock).filter(Stock.user_id == user.id, Stock.is_active == True).count()
search = db.query(Stock).filter(Stock.user_id == user.id, Stock.is_active == False).count()

print(f"\n{'='*40}")
print(f"  拉取完成!")
print(f"  {'='*30}")
print(f"  数据来源: {source}")
print(f"  新增入库: {added} 只")
print(f"  其中上证: {sh} 只")
print(f"  其中深证: {sz} 只")
print(f"  已监控:   {active} 只（不受影响）")
print(f"  搜索库:   {search} 只")
print(f"  总计:     {total_stocks} 只")
print(f"{'='*40}")
db.close()
