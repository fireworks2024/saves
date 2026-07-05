# -*- coding: utf-8 -*-
"""
账单解析器 — 将 OCR 原始文本转为结构化交易记录

支持格式：
- 微信账单（默认）
- 支付宝账单（待扩展）
- 银行流水（待扩展）

流程：
  1. 清洗 — 去除 OCR 噪声/单字垃圾
  2. 识别 — 检测金额行和日期行
  3. 分组 — 按 (商户→金额→日期) 三元组构建交易
  4. 输出 — 结构化 JSON
"""
import re
from datetime import datetime


# ─── 微信账单解析 ───

# 已知的无用/噪声行（微信账单界面元素）
WECHAT_NOISE = {
    "账单", "全部账单", "查找交易", "收支统计>", "收支统计",
    "X", "GO", "公", "A", "H", "C", "B", "D", "E", "F",
}

# 金额正则：-22.00 / 1006.08 / -6.00
RE_AMOUNT = re.compile(r'^[+-]?\d+\.\d{2}$')

# 日期正则：6月30日20:43 或 6月26日 20:59 或 6月23日20:2(截断)
RE_DATE = re.compile(r'(\d{1,2})月(\d{1,2})日\s*(\d{1,2}:\d{2})')

# 汇总行：支出￥xxx收入￥xxx
RE_SUMMARY = re.compile(r'支出[￥¥]\d+\.\d{2}收入[￥¥]\d+\.\d{2}')


def is_noise(line):
    """判断是否为噪声行"""
    line = line.strip()
    if not line:
        return True
    if line in WECHAT_NOISE:
        return True
    # 单字符 + 非数字/日期的行
    if len(line) <= 2 and not RE_DATE.search(line) and not RE_AMOUNT.match(line):
        return True
    return False


def is_amount_line(line):
    """判断是否为金额行"""
    line = line.strip()
    if RE_AMOUNT.match(line):
        return True
    return False


def is_date_line(line):
    """判断是否为日期行"""
    return bool(RE_DATE.search(line.strip()))


def parse_amount(text):
    """解析金额，返回 (数值, 类型: expense/income)"""
    text = text.strip().replace(',', '')
    # 去掉 ￥¥
    text = text.replace('￥', '').replace('¥', '')
    if text.startswith('-'):
        return float(text), 'expense'
    else:
        return float(text), 'income'


def parse_wechat_bill(lines):
    """
    解析微信账单文本
    
    返回:
        {
            "month": "2026年6月",
            "summary": {"expense": 985.61, "income": 1006.08},
            "transactions": [
                {"merchant": "随愿零食量贩", "amount": -22.00, "type": "expense",
                 "date": "2026-06-30", "time": "20:43", "raw_date": "6月30日20:43"},
                ...
            ]
        }
    """
    result = {
        "month": "",
        "summary": {},
        "transactions": [],
    }
    
    # 第1遍：提取月份和汇总
    month = ""
    expense_total = 0
    income_total = 0
    for line in lines:
        line = line.strip()
        m = re.search(r'(\d{4})年(\d{1,2})月', line)
        if m:
            month = f"{m.group(1)}年{m.group(2)}月"
            result["month"] = month
            # 再检查同一行是否有汇总
            sm = RE_SUMMARY.search(line)
            if sm:
                # 支出￥985.61收入￥1006.08
                parts = re.findall(r'[￥¥](\d+\.\d{2})', line)
                if len(parts) >= 2:
                    result["summary"] = {
                        "expense": float(parts[0]),
                        "income": float(parts[1]),
                    }
    
    # 第2遍：提取月份和汇总（如果没有带在同一行）
    if not result["summary"]:
        for i, line in enumerate(lines):
            sm = RE_SUMMARY.search(line.strip())
            if sm:
                parts = re.findall(r'[￥¥](\d+\.\d{2})', line)
                if len(parts) >= 2:
                    result["summary"] = {
                        "expense": float(parts[0]),
                        "income": float(parts[1]),
                    }
                break
    
    # 第3遍：提取交易记录
    # 策略：找到金额行 → 向上找最近的商户名 → 向下找最近的日期
    cleaned = []
    for line in lines:
        s = line.strip()
        if not is_noise(s):
            cleaned.append(s)
    
    # 找到所有金额行的索引
    amount_indices = []
    for i, line in enumerate(cleaned):
        if is_amount_line(line):
            amount_indices.append(i)
    
    # 年份推断
    year = 2026  # 从账单内容看是2026年
    if month:
        ym = re.search(r'(\d{4})年', month)
        if ym:
            year = int(ym.group(1))
    
    # 对每个金额行，提取交易
    for idx in amount_indices:
        amount_text = cleaned[idx]
        amount_val, tx_type = parse_amount(amount_text)
        
        # 向下找最近的有效日期行
        date_text = ""
        for j in range(idx + 1, min(idx + 4, len(cleaned))):
            if is_date_line(cleaned[j]):
                date_text = cleaned[j]
                break
        
        # 向上找最近的商户名（跳过日期行）
        merchant = ""
        for j in range(idx - 1, max(idx - 5, -1), -1):
            candidate = cleaned[j]
            if is_date_line(candidate) or is_amount_line(candidate):
                continue
            if candidate and len(candidate) > 1:
                merchant = candidate
                break
        
        # 解析日期
        date_obj = parse_date_text(date_text, year)
        dt_str = date_obj.strftime("%Y-%m-%d") if date_obj else ""
        tm_str = ""
        if date_text:
            tm = re.search(r'(\d{2}:\d{2})', date_text)
            if tm:
                tm_str = tm.group(1)
        
        result["transactions"].append({
            "merchant": merchant,
            "amount": amount_val,
            "type": tx_type,
            "date": dt_str,
            "time": tm_str,
            "raw_date": date_text,
        })
    
    return result


def parse_date_text(text, year=2026):
    """解析日期文本为 datetime 对象"""
    if not text:
        return None
    m = RE_DATE.search(text)
    if m:
        month = int(m.group(1))
        day = int(m.group(2))
        time_str = m.group(3)
        try:
            return datetime.strptime(f"{year}-{month:02d}-{day:02d} {time_str}", "%Y-%m-%d %H:%M")
        except:
            pass
    return None


# ─── 自动检测账单类型 ───

def detect_bill_type(lines):
    """检测账单类型"""
    text = "\n".join(lines)
    # 微信账单特征：有月份、有支出收入汇总、有日期行
    has_bill_title = "账单" in text
    has_summary = "支出" in text and "收入" in text
    has_date = bool(re.search(r'\d{1,2}月\d{1,2}日', text))
    has_amount = bool(re.search(r'[+-]?\d+\.\d{2}', text))
    
    if has_bill_title and has_summary and has_date and has_amount:
        return "wechat"
    
    # 支付宝特征
    if "支付宝" in text or "Alipay" in text:
        return "alipay"
    return "unknown"


# ─── 主入口 ───

def parse_bill(lines, bill_type=None):
    """
    解析账单
    
    参数:
        lines: 文本行列表（或字符串，会自动按行分割）
        bill_type: "wechat" / "alipay" / None（自动检测）
    
    返回:
        {
            "success": True/False,
            "bill_type": "wechat",
            "month": "2026年6月",
            "summary": {...},
            "transactions": [...],
            "error": ""
        }
    """
    if isinstance(lines, str):
        lines = lines.split('\n')
    
    lines = [l for l in lines]  # keep original
    
    if not bill_type or bill_type == "auto":
        bill_type = detect_bill_type(lines)
    
    if bill_type == "wechat":
        data = parse_wechat_bill(lines)
        data["success"] = True
        data["bill_type"] = "wechat"
        return data
    else:
        return {
            "success": False,
            "bill_type": bill_type or "unknown",
            "error": f"暂不支持 {bill_type or 'unknown'} 格式",
            "transactions": [],
        }


# ─── 测试（直接运行） ───
if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1:
        with open(sys.argv[1], 'r', encoding='utf-8') as f:
            text = f.read()
    else:
        text = """00:14
X
账单
全部账单
查找交易
收支统计>
2026年6月
支出￥985.61收入￥1006.08
随愿零食量贩
-22.00
随癧
6月30日20:43
新疆亚克西烤肉
-6.00
6月30日20:39
京东便利店
-23.00
GO
京东便利
6月26日 20:59
中国移动
-2.64
公
中国移动
China Mobile
6月25日 02:08
 
H
拼多多平台商户
-10.75
A
6月24日 11:51
A
 
拼多多平台商户
-2.99
 
6月24日 09:14
C
 
 
拼多多平台商户
-9.00
6月24日 08:36
快剪无忧
-15.00
6月23日20:2"""
    
    import json
    result = parse_bill(text)
    print(json.dumps(result, indent=2, ensure_ascii=False))
