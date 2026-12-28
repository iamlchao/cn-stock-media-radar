#!/usr/bin/env python3
"""
龙队穿透率 θ(t) 自动更新脚本（免费免 Token · AKShare 交易所直连版）
避开易 502 的 push2delay.eastmoney.com，直接调用：
  - 上交所官方 ETF 份额: ak.fund_etf_scale_sse(date="YYYYMMDD")
  - 深交所官方 ETF 份额: ak.fund_etf_scale_szse()
  - 基金单位净值: ak.fund_open_fund_info_em / ak.fund_etf_fund_info_em
  - 沪深300 日线: ak.stock_zh_index_daily(symbol="sh000300")

用法：
  python3 update_longdui.py --start 2026-12-17 --update-html
"""
import argparse
import os
import re
import sys

ANCHOR = {
    "date": "2026-11-26",
    "D0": 1551.95,     # 亿元：直接持有（汇金+社保）
    "X0": 4123.77,     # 亿元：汇金经 ETF 间接持有
    "B0": 7890.82,     # 亿元：7 只核心宽基 ETF 篮子规模
    "P0": 3900.55,     # 沪深300 收盘点位
    "DEN0": 221986.0,  # 亿元：沪深300 调整市值
}

SSE_ETFS = ["510300", "510310", "510330", "510050", "588080"]
SZSE_ETFS = ["159919", "159915"]
ALL_ETFS = SSE_ETFS + SZSE_ETFS


def calc_theta(csi: float, basket: float) -> dict:
    rp = csi / ANCHOR["P0"]
    rb = basket / ANCHOR["B0"]
    direct = ANCHOR["D0"] * rp
    etf = ANCHOR["X0"] * rb
    den = ANCHOR["DEN0"] * rp
    theta = (direct + etf) / den * 100.0
    anchor_theta = (ANCHOR["D0"] + ANCHOR["X0"]) / ANCHOR["DEN0"] * 100.0
    return {
        "csi": round(csi, 2),
        "basket": round(basket, 2),
        "direct": round(direct, 2),
        "etf": round(etf, 2),
        "den": round(den, 1),
        "theta": round(theta, 4),
        "diff_anchor_pp": round(theta - anchor_theta, 4),
    }


def _find_col(cols, keywords):
    for kw in keywords:
        for c in cols:
            if kw in str(c):
                return c
    return None


def _to_yifen(raw_val, col_name: str) -> float:
    s = str(raw_val).replace(",", "").strip()
    v = float(s)
    if "亿份" in col_name:
        return v
    if "万份" in col_name:
        return v / 10000.0
    # 默认单位「份」（AKShare 新版已统一为份）；若数值异常小则按万份兜底
    return v / 1e8 if v > 1e8 else v / 10000.0


def fetch_csi300_map(ak, start_date: str) -> dict:
    out = {}
    # 兼容 AKShare 1.20+ (index_zh_daily_sina) 与 1.18.x (stock_zh_index_daily)
    fn = getattr(ak, "index_zh_daily_sina", None) or getattr(ak, "stock_zh_index_daily")
    df = fn(symbol="sh000300")
    date_col = _find_col(df.columns, ["date", "日期"]) or "date"
    close_col = _find_col(df.columns, ["close", "收盘"]) or "close"
    for _, r in df.iterrows():
        dt = str(r[date_col])[:10]
        if dt >= start_date:
            out[dt] = float(r[close_col])
    return out


def fetch_etf_nav_map(ak, code: str, start_date: str) -> dict:
    out = {}
    # 优先 fund_etf_fund_info_em（专为场内ETF净值设计）
    try:
        df = ak.fund_etf_fund_info_em(fund=code, start_date=start_date.replace("-", ""), end_date="20991231")
        date_col = _find_col(df.columns, ["净值日期", "日期"])
        val_col = _find_col(df.columns, ["单位净值"])
        if date_col and val_col:
            for _, r in df.iterrows():
                dt = str(r[date_col])[:10]
                if dt >= start_date:
                    out[dt] = float(r[val_col])
            if out:
                return out
    except Exception as e:
        print(f"  [提示] {code} fund_etf_fund_info_em 失败: {e}")

    try:
        df = ak.fund_open_fund_info_em(symbol=code, indicator="单位净值走势")
        date_col = _find_col(df.columns, ["净值日期", "日期"])
        val_col = _find_col(df.columns, ["单位净值"])
        if date_col and val_col:
            for _, r in df.iterrows():
                dt = str(r[date_col])[:10]
                if dt >= start_date:
                    out[dt] = float(r[val_col])
    except Exception as e:
        print(f"  [警告] {code} 净值获取失败: {e}")
    return out


def fetch_sse_shares_for_date(ak, date_str: str, verbose=False) -> dict:
    compact = date_str.replace("-", "")
    res = {}
    try:
        df = ak.fund_etf_scale_sse(date=compact)
    except Exception as e:
        print(f"  [上交所 {date_str}] 调用异常: {e}")
        return res
    if df is None or df.empty:
        if verbose:
            print(f"  [上交所 {date_str}] 返回为空（可能尚未披露该日份额）")
        return res

    code_col = _find_col(df.columns, ["基金代码", "代码", "证券代码"])
    share_col = _find_col(df.columns, ["基金份额", "总份额", "份额"])
    if not code_col or not share_col:
        print(f"  [上交所 {date_str}] 未识别列名: {list(df.columns)}")
        return res

    if verbose:
        print(f"  [上交所 {date_str}] 列={list(df.columns)} | 匹配份额列='{share_col}'")

    for _, r in df.iterrows():
        code = str(r[code_col]).strip().zfill(6)
        if code in SSE_ETFS:
            try:
                res[code] = _to_yifen(r[share_col], str(share_col))
            except Exception as e:
                print(f"  [上交所 {date_str}] 解析 {code} 失败: {e} (原值={r[share_col]})")
    return res


def fetch_szse_shares_latest(ak) -> dict:
    import time
    res = {}
    # 1) 优先深交所官网接口（带 3 次重试）
    for attempt in range(1, 4):
        try:
            df = ak.fund_etf_scale_szse()
            if df is not None and not df.empty:
                code_col = _find_col(df.columns, ["基金代码", "证券代码", "代码"])
                share_col = _find_col(df.columns, ["当前规模", "基金份额", "总份额", "份额", "规模"])
                if code_col and share_col:
                    print(f"  [深交所] 列={list(df.columns)} | 匹配份额列='{share_col}'")
                    for _, r in df.iterrows():
                        code = str(r[code_col]).strip().zfill(6)
                        if code in SZSE_ETFS:
                            try:
                                res[code] = _to_yifen(r[share_col], str(share_col))
                            except Exception as e:
                                print(f"  [深交所] 解析 {code} 失败: {e} (原值={r[share_col]})")
                    if len(res) == len(SZSE_ETFS):
                        return res
            print(f"  [深交所] 第 {attempt} 次返回为空或不全，重试中...")
        except Exception as e:
            print(f"  [深交所] 第 {attempt} 次调用异常: {e}")
        time.sleep(2 * attempt)

    # 2) 备选兜底：东方财富场内 ETF 实时总市值 / 最新价（或东方财富基金规模 API，防深交所封海外 IP）
    try:
        df_em = ak.fund_etf_spot_em()
        code_col = _find_col(df_em.columns, ["代码", "基金代码"])
        mv_col = _find_col(df_em.columns, ["总市值", "流通市值"])
        price_col = _find_col(df_em.columns, ["最新价", "收盘价"])
        if code_col and mv_col and price_col:
            for _, r in df_em.iterrows():
                code = str(r[code_col]).strip().zfill(6)
                if code in SZSE_ETFS and code not in res:
                    mv = float(r[mv_col])
                    px = float(r[price_col])
                    if mv > 0 and px > 0:
                        res[code] = (mv / px) / 1e8
            if len(res) == len(SZSE_ETFS):
                print(f"  [深交所-备选东方财富] 成功获取份额(亿份): {res}")
                return res
    except Exception as e:
        print(f"  [深交所-备选东方财富] 失败: {e}")

    print(f"  [深交所-错误] 官网重试 3 次与东方财富备选接口均失败，已拿到: {res}")
    return res


def update_html_file(rows: list, html_path: str):
    if not os.path.exists(html_path):
        print(f"[警告] 未找到 {html_path}，跳过自动回写")
        return
    with open(html_path, "r", encoding="utf-8") as f:
        text = f.read()

    m = re.search(r"(const rawHistory = \[)(.*?)(\n      \];)", text, flags=re.S)
    if not m:
        print("[警告] 未在 index.html 中找到 rawHistory 数组，跳过自动回写")
        return

    existing_dates = set(re.findall(r'"(\d{4}-\d{2}-\d{2})"', m.group(2)))
    new_lines = [
        f'        ["{dt}", {csi:.2f}, {basket:.2f}]'
        for dt, csi, basket in rows
        if dt not in existing_dates
    ]
    if not new_lines:
        print("index.html 已包含全部拉取日期，无需重复追加。")
        return

    body = m.group(2).rstrip()
    if body.endswith("]"):
        body += ","
    updated = body + "\n" + ",\n".join(new_lines)
    text = text[:m.start(2)] + updated + text[m.end(2):]
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"已向 {html_path} 追加 {len(new_lines)} 个新交易日！")


def main():
    p = argparse.ArgumentParser(description="龙队穿透率 θ(t) 更新脚本（AKShare 交易所直连版）")
    p.add_argument("--start", default="auto", help="起始日期 YYYY-MM-DD（默认 auto 自动取 index.html 最新日期）")
    p.add_argument("--csi", type=float, help="手动验算：沪深300收盘点位 P(t)")
    p.add_argument("--basket", type=float, help="手动验算：7只ETF篮子规模合计 B(t)（亿元）")
    p.add_argument("--update-html", action="store_true", help="自动追加新日期到同目录 index.html")
    args = p.parse_args()

    if args.csi and args.basket:
        res = calc_theta(args.csi, args.basket)
        print(
            f'θ(t) = {res["theta"]:.2f}% | 直接持有 {res["direct"]:.1f}亿 | '
            f'ETF间接 {res["etf"]:.1f}亿 | 调整市值 {res["den"]:.0f}亿 | '
            f'较11-26锚点 {res["diff_anchor_pp"]:+.2f}pp'
        )
        return

    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    start_date = args.start
    if start_date == "auto":
        start_date = "2026-12-17"
        if os.path.exists(html_path):
            with open(html_path, "r", encoding="utf-8") as f:
                m = re.search(r"(const rawHistory = \[)(.*?)(\n      \];)", f.read(), flags=re.S)
                if m:
                    existing = sorted(re.findall(r'"(\d{4}-\d{2}-\d{2})"', m.group(2)))
                    if existing:
                        start_date = existing[-1]
        print(f"自动检测起始日期: {start_date}")

    import akshare as ak
    print(f"AKShare 版本: {getattr(ak, '__version__', 'unknown')}")

    print("1/3 拉取沪深300收盘点位...")
    csi_map = fetch_csi300_map(ak, start_date)
    dates = sorted(csi_map.keys())
    if not dates:
        print(f"    自 {start_date} 起暂无新交易日数据，正常退出。")
        return
    print(f"    已获取 {len(dates)} 个交易日: {dates[0]} → {dates[-1]}")

    print("2/3 拉取深交所最新份额 + 7 只 ETF 历史净值...")
    sz_latest = fetch_szse_shares_latest(ak)
    print(f"    深交所份额(亿份): {sz_latest}")

    nav_maps = {}
    for c in ALL_ETFS:
        nav_maps[c] = fetch_etf_nav_map(ak, c, start_date)
        print(f"    {c} 净值天数: {len(nav_maps[c])}")

    print("3/3 按日拉取上交所份额并汇总计算 θ(t)...")
    rows = []
    for i, dt in enumerate(dates):
        sh = fetch_sse_shares_for_date(ak, dt, verbose=(i == 0 or i == len(dates) - 1))
        if len(sh) < len(SSE_ETFS):
            print(f"  [{dt}] 上交所仅拿到 {len(sh)}/{len(SSE_ETFS)}: {list(sh.keys())}")
            continue
        total_b = 0.0
        missing = []
        for c in SSE_ETFS:
            if dt in nav_maps.get(c, {}):
                total_b += sh[c] * nav_maps[c][dt]
            else:
                missing.append(c)
        for c in SZSE_ETFS:
            if c in sz_latest and dt in nav_maps.get(c, {}):
                total_b += sz_latest[c] * nav_maps[c][dt]
            else:
                missing.append(c)
        if missing:
            print(f"  [{dt}] 缺失净值或深交所份额: {missing}")
            continue

        rows.append((dt, csi_map[dt], total_b))
        res = calc_theta(csi_map[dt], total_b)
        print(f'  ["{dt}", {res["csi"]:.2f}, {res["basket"]:.2f}], // θ={res["theta"]:.2f}% (较锚点 {res["diff_anchor_pp"]:+.2f}pp)')

    if rows and args.update_html:
        html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
        update_html_file(rows, html_path)

    print("\n对账基准: 2026-12-17 沪深300=3992.54、7只篮子=8932.18亿 → 应得 θ=2.75%")
    print("提示: 深交所免费接口仅返回最新当日份额，历史日期（如 12-17）若与基准略有差异属正常，最新一日最准。")


if __name__ == "__main__":
    main()
