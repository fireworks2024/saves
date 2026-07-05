# -*- coding: utf-8 -*-
"""
CSV 导入导出处理器
支持标准 5 字段格式：日期,交易对方,描述,分类,金额
自动识别微信/支付宝 CSV 格式并做字段映射
"""
import csv
import io
import re
import os

# ─── 标准字段定义 ───
REQUIRED_FIELDS = ["日期", "交易对方", "描述", "分类", "金额"]

# ─── 字段映射表 ───
# key = CSV 中的列名（各种变体），value = 标准字段
FIELD_ALIASES = {
    # 日期
    "交易时间": "日期",
    "时间": "日期",
    "date": "日期",
    "日期": "日期",
    
    # 交易对方
    "交易对方": "交易对方",
    "对方": "交易对方",
    "商户": "交易对方",
    "商家": "交易对方",
    "counterparty": "交易对方",
    "payee": "交易对方",
    
    # 描述
    "商品说明": "描述",
    "商品": "描述",
    "备注": "描述",
    "摘要": "描述",
    "description": "描述",
    "memo": "描述",
    "描述": "描述",
    
    # 分类
    "分类": "分类",
    "交易分类": "分类",
    "类别": "分类",
    "类型": "分类",
    "category": "分类",
    
    # 金额
    "金额（元）": "金额",
    "金额": "金额",
    "交易金额": "金额",
    "amount": "金额",
    "money": "金额",
    
# 类型推断（辅助字段）
"收/支": "_收支",
"收入/支出": "_收支",
"direction": "_收支",
"交易类型": "_类型",
}

# ─── 分类映射 ───
# CSV 中的分类名 → (系统key, 显示名, Material图标)
CATEGORY_MAP = {
    # 支出类
    "餐饮":       ("food", "餐饮美食", "restaurant"),
    "餐饮美食":   ("food", "餐饮美食", "restaurant"),
    "美食":       ("food", "餐饮美食", "restaurant"),
    "吃饭":       ("food", "餐饮美食", "restaurant"),
    
    "交通":       ("transport", "交通出行", "directions_car"),
    "交通出行":   ("transport", "交通出行", "directions_car"),
    "出行":       ("transport", "交通出行", "directions_car"),
    "加油":       ("transport", "交通出行", "directions_car"),
    
    "购物":       ("shopping", "购物消费", "shopping_cart"),
    "购物消费":   ("shopping", "购物消费", "shopping_cart"),
    "电商":       ("shopping", "购物消费", "shopping_cart"),
    
    "娱乐":       ("entertainment", "休闲娱乐", "sports_esports"),
    "休闲娱乐":   ("entertainment", "休闲娱乐", "sports_esports"),
    
    "居家":       ("housing", "居家生活", "home"),
    "居家生活":   ("housing", "居家生活", "home"),
    "生活":       ("housing", "居家生活", "home"),
    "日用":       ("housing", "居家生活", "home"),
    
    "医疗":       ("health", "医疗健康", "local_hospital"),
    "医疗健康":   ("health", "医疗健康", "local_hospital"),
    "健康":       ("health", "医疗健康", "local_hospital"),
    "药品":       ("health", "医疗健康", "local_hospital"),
    
    "教育":       ("education", "教育培训", "school"),
    "教育培训":   ("education", "教育培训", "school"),
    "学习":       ("education", "教育培训", "school"),
    
    "通讯":       ("housing", "居家生活", "home"),  # 话费归入居家
    
    # 收入类
    "薪资":       ("salary", "薪资收入", "payments"),
    "薪资收入":   ("salary", "薪资收入", "payments"),
    "工资":       ("salary", "薪资收入", "payments"),
    
    "奖金":       ("bonus", "奖金分红", "celebration"),
    "奖金分红":   ("bonus", "奖金分红", "celebration"),
    
    "投资":       ("investment", "投资收益", "trending_up"),
    "投资收益":   ("investment", "投资收益", "trending_up"),
    "理财":       ("investment", "投资收益", "trending_up"),
    "利息":       ("investment", "投资收益", "trending_up"),
}

# 默认分类
DEFAULT_CATEGORY_EXPENSE = ("other", "其他", "category")
DEFAULT_CATEGORY_INCOME = ("other", "其他收入", "attach_money")


def normalize_category(cat_name, tx_type="expense"):
    """
    将 CSV 中的分类名标准化为系统分类
    
    返回: { "key": "food", "name": "餐饮美食", "icon": "restaurant" }
    """
    if not cat_name:
        default = DEFAULT_CATEGORY_EXPENSE if tx_type == "expense" else DEFAULT_CATEGORY_INCOME
        return {"key": default[0], "name": default[1], "icon": default[2]}
    
    cat_name = cat_name.strip()
    
    # 精确匹配
    if cat_name in CATEGORY_MAP:
        k, n, icon = CATEGORY_MAP[cat_name]
        return {"key": k, "name": n, "icon": icon}
    
    # 关键词匹配
    for keyword, (k, n, icon) in CATEGORY_MAP.items():
        if keyword in cat_name or cat_name in keyword:
            return {"key": k, "name": n, "icon": icon}
    
    default = DEFAULT_CATEGORY_EXPENSE if tx_type == "expense" else DEFAULT_CATEGORY_INCOME
    return {"key": default[0], "name": default[1], "icon": default[2]}

# 收支映射
INCOME_KEYWORDS = ["收入", "入账", "转账收入", "收款", "退款", "红包"]
EXPENSE_KEYWORDS = ["支出", "消费", "转账支出", "付款"]


def detect_csv_format(headers):
    """
    检测 CSV 格式：标准 5 字段 / 微信 / 支付宝 / 未知
    
    返回: { "format": "standard"/"wechat"/"alipay"/"unknown", "mapping": {...}, "missing": [...] }
    """
    # 清理列名
    cleaned = []
    for h in headers:
        h = h.strip().replace('\ufeff', '')  # 去除 BOM
        cleaned.append(h)
    
    # 尝试映射每个列名到标准字段
    mapping = {}  # CSV列名 → 标准字段名
    mapped_fields = set()
    
    for col_name in cleaned:
        col_clean = col_name.strip()
        if col_clean in FIELD_ALIASES:
            std_field = FIELD_ALIASES[col_clean]
            mapping[col_name] = std_field
            if std_field in REQUIRED_FIELDS:
                mapped_fields.add(std_field)
    
    # 检测格式
    missing = [f for f in REQUIRED_FIELDS if f not in mapped_fields]
    
    # 判断平台
    col_set = set(c.lower().strip() for c in cleaned)
    fmt = "unknown"
    if not missing:
        fmt = "standard"
    elif "交易时间" in col_set and "商品说明" in col_set:
        fmt = "alipay"
    elif "交易时间" in col_set and "商品" in col_set:
        fmt = "wechat"
    
    return {
        "format": fmt,
        "mapping": mapping,
        "missing": missing,
        "headers": cleaned,
        "has_all_fields": len(missing) == 0,
    }


def parse_value_amount(value_str, direction=None):
    """
    解析金额，返回 (数值, 类型)
    金额为负数表示支出，正数表示收入
    """
    if value_str is None:
        return 0, "unknown"
    
    # 去除货币符号和空格
    text = str(value_str).strip()
    text = text.replace('¥', '').replace('￥', '').replace(',', '').replace(' ', '')
    
    try:
        val = float(text)
    except ValueError:
        return 0, "unknown"
    
    # 如果值 > 0 且有 direction 信息，根据方向决定正负
    if direction:
        d = direction.strip()
        if d in INCOME_KEYWORDS:
            return abs(val), "income"
        elif d in EXPENSE_KEYWORDS:
            return -abs(val), "expense"
    
    return val, "expense" if val < 0 else "income"


def parse_csv_content(content_bytes):
    """
    解析 CSV 文件内容
    
    参数:
        content_bytes: CSV 文件的二进制内容
        
    返回:
        {
            "success": True/False,
            "format": "standard"/"wechat"/"alipay",
            "headers": [...],
            "mapping": {...},
            "missing": [...],
            "transactions": [...],
            "error": "..."
        }
    """
    # 尝试多种编码
    encodings = ['utf-8-sig', 'utf-8', 'gbk', 'gb18030']
    content = None
    
    for enc in encodings:
        try:
            content = content_bytes.decode(enc)
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    
    if content is None:
        return {"success": False, "error": "无法识别文件编码，请使用 UTF-8 或 GBK 编码保存"}
    
    # 按行读取
    lines = content.split('\n')
    if not lines:
        return {"success": False, "error": "文件为空"}
    
    # 用 csv 模块解析
    try:
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)
    except Exception as e:
        return {"success": False, "error": f"CSV 解析失败: {e}"}
    
    if len(rows) < 2:
        return {"success": False, "error": "CSV 文件至少需要表头和 1 行数据"}
    
    # 检测格式
    headers = rows[0]
    # 清理表头（去除 BOM、空格等），保持与 detect_csv_format 一致
    cleaned_headers = [h.strip().replace('\ufeff', '') for h in headers]
    
    fmt_info = detect_csv_format(headers)
    
    if not fmt_info["has_all_fields"]:
        # 尝试通过映射推断（微信/支付宝格式）
        # 先检查是否可以通过收/支映射
        if "_收支" in fmt_info["mapping"].values() or "_类型" in fmt_info["mapping"].values():
            pass  # 继续处理，后面通过方向推断
        
        missing_fields = "、".join(fmt_info["missing"])
        return {
            "success": False,
            "error": f"缺少必要字段：{missing_fields}",
            "format": fmt_info["format"],
            "headers": headers,
            "mapping": fmt_info["mapping"],
            "missing": fmt_info["missing"],
        }
    
    # 解析每一行
    mapping = fmt_info["mapping"]
    direction_col = None
    for col, std in mapping.items():
        if std == "_收支" or std == "_类型":
            direction_col = col
            break
    
    transactions = []
    errors = []
    
    for i, row in enumerate(rows[1:], 2):
        if not any(cell.strip() for cell in row):
            continue  # 跳过空行
        
        # 构建行数据字典（使用清理后的表头）
        row_dict = {}
        for j, cell in enumerate(row):
            if j < len(cleaned_headers):
                row_dict[cleaned_headers[j]] = cell.strip()
        
        tx = {}
        missing_in_row = []
        
        for std_field in REQUIRED_FIELDS:
            # 查找映射
            val = None
            for col, mapped in mapping.items():
                if mapped == std_field and col in row_dict:
                    val = row_dict[col]
                    break
            if val:
                tx[std_field] = val
            else:
                missing_in_row.append(std_field)
        
        if missing_in_row:
            errors.append(f"第 {i} 行缺少字段：{'、'.join(missing_in_row)}")
            continue
        
        # 解析金额
        direction_val = row_dict.get(direction_col) if direction_col else None
        amount, tx_type = parse_value_amount(tx["金额"], direction_val)
        tx["金额"] = amount
        tx["_收支"] = tx_type
        
        # 标准化分类
        cat_info = normalize_category(tx.get("分类", ""), tx_type)
        tx["分类"] = cat_info["name"]
        tx["_cat_key"] = cat_info["key"]
        tx["_cat_icon"] = cat_info["icon"]
        
        transactions.append(tx)
    
    return {
        "success": True,
        "format": fmt_info["format"],
        "headers": headers,
        "transactions": transactions,
        "total": len(transactions),
        "errors": errors[:10] if errors else [],
    }


def generate_csv(transactions, include_header=True):
    """
    生成标准格式的 CSV 内容
    
    参数:
        transactions: [{"日期": "2026-06-30", "交易对方": "京东", "描述": "可乐", "分类": "餐饮", "金额": -23.00}]
        include_header: 是否包含表头
        
    返回: CSV 字符串
    """
    output = io.StringIO()
    writer = csv.writer(output)
    
    if include_header:
        writer.writerow(REQUIRED_FIELDS)
    
    for tx in transactions:
        writer.writerow([
            tx.get("日期", ""),
            tx.get("交易对方", ""),
            tx.get("描述", ""),
            tx.get("分类", ""),
            tx.get("金额", 0),
        ])
    
    return output.getvalue()


def generate_sample_csv():
    """生成示例 CSV"""
    samples = [
        {"日期": "2026-06-30", "交易对方": "京东便利店", "描述": "矿泉水", "分类": "餐饮", "金额": -23.00},
        {"日期": "2026-06-29", "交易对方": "公司", "描述": "6月工资", "分类": "薪资收入", "金额": 15000.00},
        {"日期": "2026-06-28", "交易对方": "中国移动", "描述": "话费充值", "分类": "通讯", "金额": -50.00},
        {"日期": "2026-06-27", "交易对方": "拼多多", "描述": "日用品", "分类": "购物", "金额": -35.90},
    ]
    return generate_csv(samples)


if __name__ == '__main__':
    # 测试
    print("=== 示例 CSV ===")
    print(generate_sample_csv())
    
    # 测试解析
    csv_content = generate_sample_csv()
    result = parse_csv_content(csv_content.encode('utf-8'))
    import json
    print("=== 解析结果 ===")
    print(json.dumps(result, indent=2, ensure_ascii=False))
