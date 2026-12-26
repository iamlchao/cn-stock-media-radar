#!/usr/bin/env python3
"""
A 股媒体主推板块与概念雷达自动更新脚本（免费免 Token · AKShare 多源快讯版）
遵循 user:whatshot-cn-stock-news 去噪与分类规则：
  - 黑名单：剔除早/午盘涨停、复盘、封板率、龙虎榜、减持/解禁/澄清等噪音
  - 白名单：仅保留 4 类强催化（政策/监管、产业催化、海外映射、机构吹风）
  - 跨媒体去重：相近标题合并为 1 条独立事件并统计媒体覆盖度
  - 自动回写同目录 index.html 中的 catalystNews / sectors / radarMeta

用法：
  python3 update_media_radar.py --update-html
"""
import argparse
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

# ===== 严格噪音黑名单（先剔除再计数） =====
NOISE_KEYWORDS = [
    "午间涨停", "早盘涨停", "涨停分析", "盘后复盘", "收评", "午评", "早评",
    "封板率", "连板股", "炸板", "涨停潮", "龙虎榜", "涨幅居前", "领涨", "领跌",
    "跌停", "成交额", "主力净流入", "主力资金", "北向资金", "股价异动", "澄清公告",
    "减持", "解禁", "质押", "两融余额", "融资余额", "换手率", "振幅",
    "离岸人民币兑美元", "在岸人民币兑美元", "人民币兑美元中间价", "逆回购操作",
    "开盘报", "收盘报", "收盘涨", "收盘跌", "早盘高开", "早盘低开", "盘中震荡",
    "三大指数", "沪指", "深成指", "创业板指", "科创50",
]

# ===== 4 类真催化白名单关键词 =====
CATALYST_RULES = [
    ("政策/监管", [
        "国务院", "发改委", "工信部", "央行", "证监会", "财政部", "商务部", "国家能源局",
        "政策", "监管", "补贴", "关税", "规划", "方案", "意见", "指导", "支持", "改革",
        "印花税", "降准", "降息", "平准基金", "稳市", "国常会", "政治局", "部委",
    ]),
    ("海外映射", [
        "美国", "特斯拉", "Tesla", "英伟达", "Nvidia", "ASML", "OpenAI", "Figure",
        "苹果", "Apple", "微软", "谷歌", "Meta", "亚马逊", "国会", "法案", "出口管制",
        "制裁", "油价", "WTI", "布伦特", "美联储", "加息", "降息", "海外", "全球",
        "隔夜", "美股", "纳斯达克", "标普",
    ]),
    ("机构吹风", [
        "高盛", "摩根士丹利", "摩根大通", "花旗", "瑞银", "美银", "野村", "SEMI",
        "中信证券", "中金", "研报", "预测", "预计", "上调", "下调", "超配", "低配",
        "目标价", "评级", "展望", "策略", "机构", "景气", "拐点",
    ]),
    ("产业催化", [
        "涨价", "提价", "缺货", "供需", "停产", "爆炸", "事故", "产能", "发布", "推出",
        "首发", "量产", "突破", "订单", "中标", "签约", "合作", "并购", "重组", "回购",
        "具身智能", "大模型", "芯片", "光刻", "核电", "算力", "商业航天", "低空",
        "电池", "固态", "储能", "创新药", "机器人", "自动驾驶",
    ]),
]

# ===== 行业 / 概念映射 =====
SECTOR_RULES = [
    ("人形机器人 / 物理AI", ["机器人", "具身智能", "人形", "减速器", "丝杠", "Optimus", "Figure", "灵巧手", "物理AI", "物理 AI"]),
    ("半导体 / 算力硬件", ["半导体", "芯片", "光刻", "晶圆", "存储", "HBM", "算力", "GPU", "CPO", "光模块", "PCB", "先进封装", "出口管制", "英伟达", "ASML"]),
    ("AI应用 / 软件传媒", ["AI", "人工智能", "大模型", "Agent", "智能体", "SaaS", "传媒", "短剧", "游戏", "多模态", "OpenAI", "Kimi", "DeepSeek"]),
    ("宏观政策 / 资本市场", ["央行", "证监会", "平准基金", "稳市", "降准", "降息", "印花税", "财政", "国常会", "互联互通", "高盛", "策略展望", "港股", "沪深300", "A股"]),
    ("化工 / 周期能源", ["化工", "染料", "油价", "WTI", "布伦特", "原油", "天然气", "煤炭", "钢铁", "铜", "铝", "锂", "稀土", "黄金", "有色", "回购", "涨价", "爆炸"]),
    ("新能源 / 锂电储能", ["新能源", "锂电", "固态电池", "储能", "光伏", "风电", "特高压", "充电桩", "电网", "核电", "氢能"]),
    ("大消费 / 政策", ["消费", "社零", "白酒", "食品", "饮料", "旅游", "免税", "餐饮", "家电", "零售", "补贴", "以旧换新"]),
    ("医药 / 创新药", ["医药", "创新药", "CXO", "医疗", "疫苗", "生物", "医保", "集采", "GLP-1", "ADC"]),
    ("军工 / 商业航天", ["军工", "商业航天", "卫星", "火箭", "低轨", "导弹", "航空", "航发", "船舶"]),
    ("低空经济 / 智驾", ["低空", "eVTOL", "无人机", "智能驾驶", "自动驾驶", "智驾", "车路云", "Robotaxi", "特斯拉"]),
]

# 常见龙头股映射（仅当标题中显式提及才标出，避免硬猜）
KNOWN_STOCKS = [
    "中际旭创", "新易盛", "东山精密", "沪电股份", "东方嘉盛", "西陇科学", "华亚智能",
    "斯菱智驱", "恒工精密", "翔楼新材", "绿的谐波", "三花智控", "拓普集团", "鸣志电器",
    "浙江龙盛", "闰土股份", "善水科技", "山东墨龙", "淮北矿业", "重庆钢铁", "鞍钢股份",
    "安记食品", "同庆楼", "好当家", "东方海洋", "贵州茅台", "五粮液", "美的集团",
    "宁德时代", "比亚迪", "阳光电源", "隆基绿能", "寒武纪", "中芯国际", "北方华创",
    "中微公司", "海光信息", "浪潮信息", "工业富联", "立讯精密", "药明康德", "恒瑞医药",
    "百济神州", "中国船舶", "中航沈飞", "航天电子", "中信证券", "东方财富", "同花顺",
    "长江电力", "中国石油", "中国海油", "中国神华", "紫金矿业", "洛阳钼业",
]

STAGE_STYLES = {
    "持续升温": "bg-[#F43F5E]/15 text-[#FDA4AF] border-[#F43F5E]/35",
    "托底定调": "bg-[#F59E0B]/15 text-[#FCD34D] border-[#F59E0B]/35",
    "事件脉冲": "bg-[#22C55E]/15 text-[#4ADE80] border-[#22C55E]/35",
    "多空分歧": "bg-[#38BDF8]/15 text-[#7DD3FC] border-[#38BDF8]/35",
    "防御配置": "bg-white/10 text-[#CBD5E1] border-white/20",
}


def clean_text(s: str) -> str:
    s = re.sub(r"【[^】]*】", "", str(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_noise(title: str) -> bool:
    if len(title) < 12:
        return True
    for kw in NOISE_KEYWORDS:
        if kw in title:
            return True
    return False


def classify_catalyst(title: str):
    best_type = None
    best_score = 0
    for ctype, kws in CATALYST_RULES:
        score = sum(1 for kw in kws if kw.lower() in title.lower())
        if score > best_score:
            best_score = score
            best_type = ctype
    return best_type if best_score >= 1 else None


def classify_sector(title: str):
    best_sec = None
    best_score = 0
    for sec, kws in SECTOR_RULES:
        score = sum(1 for kw in kws if kw.lower() in title.lower())
        if score > best_score:
            best_score = score
            best_sec = sec
    return best_sec


def extract_stocks(title: str) -> str:
    hits = [st for st in KNOWN_STOCKS if st in title]
    return "、".join(hits[:4]) if hits else "—"


def bigrams(text: str) -> set:
    t = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", text.lower())
    if len(t) < 2:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def fetch_source(name: str, fn) -> list:
    items = []
    try:
        df = fn()
        if df is None or df.empty:
            print(f"  [{name}] 返回为空")
            return items
        cols = list(df.columns)
        title_col = next((c for c in cols if any(k in str(c) for k in ["标题", "title"])), None)
        content_col = next((c for c in cols if any(k in str(c) for k in ["内容", "摘要", "content"])), None)
        date_col = next((c for c in cols if any(k in str(c) for k in ["发布日期", "日期", "发布时间", "时间", "time", "date"])), None)
        now_mmdd = datetime.now(CST).strftime("%m-%d")

        for _, r in df.head(120).iterrows():
            raw_t = clean_text(r[title_col]) if title_col else ""
            raw_c = clean_text(r[content_col]) if content_col else ""
            headline = raw_t if len(raw_t) >= 12 else (raw_c[:72] + ("…" if len(raw_c) > 72 else ""))
            if not headline:
                continue
            dt_str = str(r[date_col]) if date_col else ""
            # 先匹配完整 YYYY-MM-DD，避免把 2026-12-25 误截成 26-12
            m_dt = re.search(r"\d{4}-(\d{2}-\d{2})", dt_str) or re.search(r"(?<!\d)(\d{2}-\d{2})(?!\d)", dt_str)
            mmdd = m_dt.group(1) if m_dt else now_mmdd
            items.append({"source": name, "date": mmdd, "title": headline, "full": f"{raw_t} {raw_c}"})
        print(f"  [{name}] 抓取 {len(items)} 条快讯")
    except Exception as e:
        print(f"  [{name}] 跳过（异常）: {e}")
    return items


def build_radar_data(raw_items: list, max_events: int = 18):
    noise_count = 0
    candidates = []
    for it in raw_items:
        t = it["title"]
        if is_noise(t):
            noise_count += 1
            continue
        ctype = classify_catalyst(t)
        if not ctype:
            continue
        sec = classify_sector(t)
        if not sec:
            continue
        candidates.append({
            "date": it["date"],
            "title": t,
            "sector": sec,
            "type": ctype,
            "stocks": extract_stocks(it["full"]),
            "source": it["source"],
            "bg": bigrams(t),
        })

    # 跨媒体去重聚类
    clusters = []
    for c in candidates:
        matched = None
        for cl in clusters:
            if jaccard(c["bg"], cl["bg"]) >= 0.42:
                matched = cl
                break
        if matched:
            matched["sources"].add(c["source"])
            if matched["stocks"] == "—" and c["stocks"] != "—":
                matched["stocks"] = c["stocks"]
        else:
            clusters.append({
                "date": c["date"],
                "title": c["title"],
                "sector": c["sector"],
                "type": c["type"],
                "stocks": c["stocks"],
                "sources": {c["source"]},
                "bg": c["bg"],
            })

    # 优先保留多源共振 + 最新事件
    clusters.sort(key=lambda x: (len(x["sources"]), x["date"]), reverse=True)
    selected = clusters[:max_events]

    catalyst_news = [
        {
            "date": x["date"],
            "title": x["title"],
            "sector": x["sector"],
            "type": x["type"],
            "stocks": x["stocks"],
        }
        for x in selected
    ]

    # 统计 TOP 5 行业/概念
    sec_events = defaultdict(list)
    for x in selected:
        sec_events[x["sector"]].append(x)

    sectors = []
    for name, evs in sorted(sec_events.items(), key=lambda kv: len(kv[1]), reverse=True)[:5]:
        type_cnt = Counter(e["type"] for e in evs)
        top_types = [k for k, _ in type_cnt.most_common(2)]
        driver = " + ".join(top_types)
        if len(evs) >= 4:
            stage = "持续升温"
        elif "政策/监管" in top_types:
            stage = "托底定调"
        elif "海外映射" in top_types and "机构吹风" in top_types:
            stage = "多空分歧"
        elif "产业催化" in top_types:
            stage = "事件脉冲"
        else:
            stage = "防御配置"
        stock_list = []
        for e in evs:
            if e["stocks"] != "—":
                for st in e["stocks"].split("、"):
                    if st not in stock_list:
                        stock_list.append(st)
        sectors.append({
            "name": name,
            "count": len(evs),
            "driver": driver,
            "stage": stage,
            "stageCls": STAGE_STYLES[stage],
            "stocks": "、".join(stock_list[:4]) if stock_list else "—",
        })

    dates = sorted({x["date"] for x in selected})
    now_year = datetime.now(CST).strftime("%Y")
    if dates:
        rng = f"{now_year}-{dates[0]} 至 {dates[-1]}"
        short_rng = f"{dates[0]} → {dates[-1]}" if dates[0] != dates[-1] else dates[0]
    else:
        today = datetime.now(CST).strftime("%m-%d")
        rng = f"{now_year}-{today}"
        short_rng = today

    meta = {"range": rng, "shortRange": short_rng, "noiseFiltered": noise_count}
    return catalyst_news, sectors, meta


def update_html(html_path: str, catalyst_news: list, sectors: list, meta: dict):
    if not os.path.exists(html_path):
        print(f"[警告] 未找到 {html_path}")
        return
    with open(html_path, "r", encoding="utf-8") as f:
        text = f.read()

    news_js = json.dumps(catalyst_news, ensure_ascii=False, indent=8)
    news_js = "const catalystNews = " + news_js[:-1] + "      ];"
    sec_js = json.dumps(sectors, ensure_ascii=False, indent=8)
    sec_js = "const sectors = " + sec_js[:-1] + "      ];"
    meta_js = f'const radarMeta = {json.dumps(meta, ensure_ascii=False)};'

    new_text, n1 = re.subn(r"const catalystNews = \[.*?\n      \];", news_js, text, flags=re.S)
    new_text, n2 = re.subn(r"const sectors = \[.*?\n      \];", sec_js, new_text, flags=re.S)
    new_text, n3 = re.subn(r"const radarMeta = \{.*?\};", meta_js, new_text)

    if n1 == 0 or n2 == 0:
        print(f"[警告] 未能在 {html_path} 中完整匹配替换锚点 (news={n1}, sectors={n2}, meta={n3})")
        return

    with open(html_path, "w", encoding="utf-8") as f:
        f.write(new_text)
    print(f"已更新 {html_path}：{len(catalyst_news)} 条催化事件，{len(sectors)} 个主推板块，拦截噪音 {meta['noiseFiltered']} 条。")


def main():
    p = argparse.ArgumentParser(description="A 股媒体主推雷达更新脚本（AKShare 多源去噪版）")
    p.add_argument("--update-html", action="store_true", help="将最新结果回写到同目录 index.html")
    p.add_argument("--max-events", type=int, default=18, help="最多保留独立催化事件数")
    args = p.parse_args()

    import akshare as ak
    print(f"AKShare 版本: {getattr(ak, '__version__', 'unknown')}")

    raw = []
    sources = [
        ("财联社", lambda: ak.stock_info_global_cls(symbol="全部")),
        ("东方财富", lambda: ak.stock_info_global_em()),
        ("同花顺", lambda: ak.stock_info_global_ths()),
        ("新浪财经", lambda: ak.stock_info_global_sina()),
    ]
    for name, fn in sources:
        raw.extend(fetch_source(name, fn))

    if not raw:
        print("[提示] 未抓到任何快讯，保留现有 index.html 内容并正常退出。")
        return

    catalyst_news, sectors, meta = build_radar_data(raw, max_events=args.max_events)
    if len(catalyst_news) < 4:
        print(f"[提示] 过滤后仅剩 {len(catalyst_news)} 条催化（低于安全阈值 4），保留现有数据避免页面空白。")
        return

    print(f"周期 {meta['range']} | 独立催化 {len(catalyst_news)} 条 | 拦截噪音 {meta['noiseFiltered']} 条")
    for s in sectors:
        print(f"  - {s['name']}｜{s['count']}条｜{s['driver']}｜{s['stage']}｜{s['stocks']}")

    if args.update_html:
        html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
        update_html(html_path, catalyst_news, sectors, meta)


if __name__ == "__main__":
    main()
