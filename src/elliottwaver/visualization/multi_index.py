"""Portable index board with no external resources."""

from collections import Counter
from html import escape
from os.path import relpath
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from elliottwaver.schemas.multi_index import Batch, IndexRow, PeriodResult
from elliottwaver.visualization.brief_text import direction_text, timeframe_text


def heading(b: Batch) -> str:
    return (
        f"{b.title} · {b.mode} · {b.cutoff.strftime('%Y-%m-%d %H:%M %Z')} · {len(b.rows)} 项 · "
        + ("含不可用项" if b.exit_code else "完成")
    )


def overview(b: Batch) -> str:
    periods = [r.periods["1d"] for r in b.rows]
    n = len(periods)
    counts = Counter(p.waves[0].title.split(" · ")[0] if p.waves else "未得主选" for p in periods)
    return "　".join(
        [
            *(f"{k} {v}/{n}" for k, v in counts.items()),
            f"需重数 {sum(bool(p.breach) for p in periods)}/{n}",
            f"仅观察 {sum(p.applicability.startswith('仅观察') for p in periods)}/{n}",
            f"有生效预案 {sum(p.active for p in periods)}/{n}",
            f"日线缺证或失败 {sum(bool(p.code or p.quality != 'CHECKED') for p in periods)}/{n}",
        ]
    )


def primary(p: PeriodResult) -> str:
    return p.waves[0].title if p.waves else "暂无合格数法" if p.archive else "暂无判断"


def stamp(row: IndexRow, p: PeriodResult) -> str:
    if p.end:
        return p.end.astimezone(
            ZoneInfo("America/New_York" if row.market == "US" else "Asia/Shanghai")
        ).strftime("%m-%d %H:%M %Z")
    return str(p.session or "")


def sections(row: IndexRow) -> list[list[str]]:
    main, cycles, signals, history = [], [], [], []
    for tf, missing in [
        ("1d", "未取得"),
        ("1w", "缺完整周背景"),
        ("15m", "未运行"),
        ("60m", "缺完整小时背景"),
    ]:
        label = timeframe_text(tf)
        p = row.periods.get(tf)
        dest = main if tf == "1d" else cycles
        if not p or not p.archive:
            reasons = {
                "RECAP": f"只读复盘 · {stamp(row, p)} · {p.reason}" if p else "",
                "CLOSED": "当前休市",
                "AWAITING_BAR": "首栏未到可用时间",
                "UNPUBLISHED": "未发行",
            }
            dest.append(
                label + " · " + (reasons.get(p.state, p.reason or p.state) if p else missing)
            )
            if p and p.prior:
                history.append(
                    label
                    + " · "
                    + " / ".join(p.changes)
                    + " · 上批 "
                    + (p.prior["primary"] or p.prior["status"])
                )
            continue
        dest.append(label + " · " + primary(p))
        if p.state == "RECAP":
            dest.append("只读复盘 · 未发行")
            dest.extend(s for s in p.summary if "正式日线待核" in s or s.startswith("分时"))
        quality = {
            "CHECKED": "行情已核",
            "STALE": "行情过期",
            "GAPS": "行情缺口",
            "LATE": "晚到",
            "UNKNOWN": "覆盖待核",
            "RANGE_UNVERIFIED": "高低价缺证",
        }.get(p.quality, p.quality)
        dest.append(
            " · ".join(
                filter(
                    None,
                    [
                        stamp(row, p),
                        str(p.price) if p.price is not None else "",
                        quality,
                        "搜索受限" if p.search == "TRUNCATED" else "",
                        "未发行" if p.state == "UNPUBLISHED" else "",
                        "已核复用" if p.state == "REUSED" else "",
                    ],
                )
            )
        )
        if p.waves:
            w = p.waves[0]
            dest.append(
                "原推演暂停沿用"
                if p.breach
                else ("原候选下一段" if p.quality != "CHECKED" or p.review else "下一段")
                + direction_text(w.bias)
            )
            if tf == "1d":
                if w.points:
                    pt = w.points[-1]
                    dest.append(
                        f"{pt.label} 点 {pt.price} · "
                        + ("已确认" if pt.state == "CONFIRMED" else "发展中或起点待核")
                    )
                dest.extend([w.proof, p.applicability])
                if p.review:
                    dest.append(p.review.lead)
                    if p.review.leg:
                        cycles.append(p.review.leg)
                    if p.review.changes:
                        history.append("解释演化 · " + p.review.changes[0])
                if not p.breach and (not p.review or p.review.tier == "OBSERVABLE"):
                    dest.append(
                        "候选目标 " + w.targets[0]
                        if w.targets and p.quality == "CHECKED"
                        else "缺可用目标或行情证据"
                    )
                opposing = next((v for v in p.waves[1:] if v.bias != w.bias), None)
                if opposing:
                    dest.append(
                        f"第 {opposing.rank} 名分歧 · {opposing.title} · 下一段{direction_text(opposing.bias)}"
                    )
        if tf in ("1d", "15m"):
            if tf == "1d":
                if p.review and not p.levels:
                    signals.extend([p.review.dispute, *p.review.horizons])
                else:
                    signals.extend(p.levels or ["暂无可核观察位"])
                if not any(r.advances_stage for r in p.references):
                    signals.append("无可核推进位")
                if not p.active:
                    signals.append("无生效正式预案")
                signals.extend(p.windows)
                if any("日周父子关系待核" in line for line in p.summary):
                    signals.append("日周父子关系待核")
                signals.extend(s for s in p.summary if "冻结预案" in s)
            elif any("暂无已发行" not in s and s.startswith(("短线", "波段")) for s in p.summary):
                signals.extend("盘中 · " + s for s in p.summary if s.startswith(("短线", "波段")))
            if p.prior or "前批校验失败，无法比较" in p.changes:
                history.append(label + " · " + " / ".join(p.changes))
            if p.prior and p.prior.get("end"):
                history.append("前次末栏 " + p.prior["end"])
            if p.history:
                history.append(label + "单项前次 · " + p.history)
        elif p.prior:
            history.append(label + " · " + " / ".join(p.changes))
    if all(not p.prior and "前批校验失败，无法比较" not in p.changes for p in row.periods.values()):
        history.insert(0, "组合首次记录")
    return [main, cycles, signals or ["等待可核证据"], history or ["缺本次数据，无法比较"]]


def details(row: IndexRow) -> list[str]:
    lines = []
    for p in row.periods.values():
        if not p.archive:
            if p.state == "RECAP":
                lines.append(f"{p.timeframe} · {p.reason} · 输入 {p.snapshot}")
            continue
        lines.extend(
            [
                f"{timeframe_text(p.timeframe)} · {p.feed} · {p.scope} · {p.adjustment} · {p.reason} · {p.mode}",
                f"行情截止 {p.as_of} · 证据截止 {p.evidence} · 应见 {p.expected} · 实收 {p.observed} · 可读 {p.issued}",
                f"输入 {p.snapshot} · "
                + ("复盘摘要 " if p.state == "RECAP" else "原件 ")
                + p.archive,
            ]
        )
        if p.prior:
            lines.append(
                f"上批 {p.prior['end']} · {p.prior['primary']} · {p.prior['price']} · {p.prior['levels']} · {p.prior['status']}"
            )
        for w in p.waves:
            lines.append(
                f"第 {w.rank} 名 {w.title} · 候选权重 {w.weight:.2%}（非概率） · 级别 {w.degree} · {w.proof} · {w.differences}"
            )
            lines.extend(
                f"{pt.label} · {pt.price} · 端点 {pt.extreme} · 确认栏 {pt.confirmed or '待核'} · {pt.raw} / {pt.witness or '待核'}"
                for pt in w.points
            )
            lines.extend("原候选投射 · " + t for t in w.targets)
        if p.review and p.review.previous:
            lines.append("单项前次判断 " + p.review.previous)
        lines.extend([*p.summary, *p.details])
    return lines


def notes(b: Batch) -> str:
    if b.history_error:
        return b.history_error
    return " · ".join(
        filter(
            None,
            [
                f"上批 {b.previous_time}" if b.previous_id else "本组合首次记录",
                "新增 " + "、".join(b.added) if b.added else "",
                "移除 " + "、".join(b.removed) if b.removed else "",
            ],
        )
    )


def panels(b: Batch) -> list[str]:
    return [
        line.replace("当前下一段", "原主选下一段").replace("形态同步", "原主选形态同步")
        for group in b.panels
        for line in group["lines"]
    ]


def text_report(b: Batch, *, markdown: bool = False) -> str:
    lines = [heading(b), overview(b), notes(b)]
    for r in b.rows:
        lines.append(("\n## " if markdown else "\n") + r.name + " · " + r.symbol)
        for group in sections(r):
            lines.append("　".join(group))
        if markdown:
            lines.extend(details(r))
    lines.extend(panels(b))
    return ("  \n".join(escape(s) for s in lines) if markdown else "\n".join(lines)) + "\n"


def chart(p: PeriodResult) -> str:
    points = p.waves[0].points if p.waves else []
    if len(points) < 2:
        return ""
    low, high = min(t.price for t in points), max(t.price for t in points)
    out = ['<svg viewBox="0 0 420 152" role="img" aria-label="日线主选，按拐点顺序等距绘制">']
    prev_x, prev_y = 0.0, 0.0
    for i, t in enumerate(points):
        x = 30 + 360 * i / (len(points) - 1)
        y = 114 - 82 * (t.price - low) / (high - low or 1)
        if i:
            dash = 'stroke-dasharray="5 4"' if t.state != "CONFIRMED" else ""
            out.append(
                f'<path d="M{prev_x} {prev_y} L{x} {y}" fill="none" stroke="#08776e" stroke-width="2" {dash}/>'
            )
        out.append(
            f'<circle cx="{x}" cy="{y}" r="4" fill="#17435a"/><text x="{x}" y="{y - 10 if y < 72 else y + 20}" text-anchor="middle">{escape(t.label)} {t.price:g}</text>'
        )
        prev_x, prev_y = x, y
    return "".join(out) + "</svg><small>原主选拐点等距示意 · 虚线为未确认腿</small>"


def html(b: Batch, folder: Path, root: Path, nav: str = "") -> str:
    e = escape
    cards = []
    for i, r in enumerate(b.rows):
        p = r.periods["1d"]
        links = []
        for tf, v in r.periods.items():
            if v.path and tf in {"1d", "15m"}:
                from elliottwaver.errors import DataError
                from elliottwaver.visualization.brief_formatter import read_brief_report

                if not Path(v.path).resolve().is_relative_to(root.resolve()):
                    continue
                if b.mode == "LIVE" and folder.parent.name == "runs":
                    continue  # immutable pages must outlive an individual market's links
                if not Path(v.path).is_dir():
                    links.append(timeframe_text(tf) + "原件已到期或缺失，以历史登记为准")
                    continue
                try:
                    linked, _ = read_brief_report(Path(v.path), expected_digest=v.archive)
                except (DataError, OSError, ValueError):
                    continue
                if linked.symbol != r.symbol or linked.timeframe != tf:
                    continue
                for fn in ("index.html", "report.md", "brief.json"):
                    f = (Path(v.path) / fn).resolve()
                    if f.is_relative_to(root.resolve()) and f.is_file():
                        links.append(
                            f'<a href="{quote(relpath(f, folder))}">{timeframe_text(tf)}原件</a>'
                        )
                        break
        cells = []
        for j, group in enumerate(sections(r)):
            cells.append(
                f'<div class="cell c{j}">' + "".join(f"<p>{e(s)}</p>" for s in group) + "</div>"
            )
        flags = " ".join(
            k
            for k, v in {
                "warn": p.breach,
                "error": any(
                    q.code or q.archive and q.quality != "CHECKED" for q in r.periods.values()
                ),
                "changed": any(
                    any(x not in ("首次记录", "沿用同一根行情", "数法延续") for x in q.changes)
                    for q in r.periods.values()
                ),
            }.items()
            if v
        )
        distance = min(
            (abs(ref.condition.price / p.price - 1) for ref in p.references if p.price), default=999
        )
        cards.append(f"""<article id="r{i}" class="{flags}" data-i="{i}" data-market="{e(r.market)}" data-distance="{distance}" data-wave="{e(primary(p))}">
        <div class="grid"><header><a href="#r{i}">{e(r.name)}</a><small>{e(r.symbol)}</small><small>{e(" · ".join(o for o in r.origins if o.startswith("@")))}</small>{chart(p)}</header>
        {"".join(cells)}</div>
        <details><summary>展开数法、见证和前次依据</summary>{"　".join(links)}{"".join("<p>" + e(t) + "</p>" for t in details(r))}</details></article>""")
    directory = (
        "　".join(f'<a href="#r{i}">{e(r.name)}</a>' for i, r in enumerate(b.rows))
        if len(b.rows) > 6
        else ""
    )
    headline = "".join("<span>" + e(x) + "</span>" for x in overview(b).split("　"))
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(b.title)} · 波浪观察</title>
<style>{CSS}</style><body><main><small>{e(heading(b))}</small><h1>{headline}</h1><p>{e(notes(b))}</p>{nav}<div>{directory}</div>
<nav hidden><button id="table">总览</button><button id="cards">卡片</button><button id="all">全部详情</button><button id="intra">盘中优先</button>
<input placeholder="名称、代码、分组、浪型" aria-label="查找" id="query"><select id="filter" aria-label="筛选"><option value="">全部</option><option value="warn">需重数</option><option value="error">数据异常</option><option value="changed">变化</option></select>
<select id="sort" aria-label="排序"><option value="i">自选顺序</option><option value="market">市场</option><option value="wave">浪型</option><option value="distance">距条件</option></select><button id="reset">还原</button><output></output></nav>
<div class="grid labels"><b>指数</b><b>日线浪型与位置</b><b>周线与盘中</b><b>观察与预案</b><b>与上次相比</b></div>
<section>{"".join(cards)}</section><footer><h2>跨指数观察</h2>{"".join("<p>" + e(t) + "</p>" for t in panels(b)) or "暂无同步可比组"}<p>存档 {b.run_id} · 结构投射须复核适用性，观察价不属于正式预案。</p></footer></main><script>{JS}</script></body></html>"""


CSS = """
*{box-sizing:border-box}body{margin:0;background:#f0f4f4;color:#183145;font:14px/1.56 system-ui,sans-serif}main{max-width:1680px;margin:auto;padding:2vw}h1,h2{font-size:21px;margin:.45em 0}p{margin:3px 0}small{display:block;color:#526678;font-size:12px}nav{padding:7px 0}button,input,select{font:inherit;padding:6px 10px;margin:3px;border:1px solid #acc2c3;border-radius:6px;background:white;color:inherit}button,summary{cursor:pointer}button:hover,button:focus{background:#ddf4ee}
.grid{display:grid;grid-template-columns:11fr 23fr 19fr 27fr 20fr;gap:16px}.grid>*{min-width:0}.labels{padding:9px 15px;color:white;background:#17384a;border-radius:8px}article,footer{margin:9px 0;background:white;border:1px solid #dce6e9;border-radius:10px;padding:14px;overflow-wrap:anywhere}header a,.c0 p:first-child{font-weight:700;font-size:16px;color:#075f60}a,summary{color:#126866;text-underline-offset:4px}.warn{border-left:4px solid #c87828}.warn .c0 p:first-child{color:#974111}.error header:after{content:"资料待核";color:#934821}details{margin-top:10px;padding-top:7px;border-top:1px solid #dfebea}details p{color:#405661}svg,svg+small{display:none}svg{font:11px system-ui;width:100%;max-width:420px;background:#f4f9f9;margin:12px 0 0}
.cards section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(435px,100%),1fr));gap:12px}.cards .grid{display:flex;flex-direction:column;gap:4px}.cards header{display:contents}.cards header a{order:-4}.cards header small{order:-3}.cards svg,.cards svg+small{order:1}.cards svg,.cards svg+small{display:block}.cards .labels{display:none}.cards .cell{margin-top:10px}.intra .c1{order:-1;display:flex;flex-direction:column}.intra .c1 p:nth-child(-n+3){order:1}.intra header{order:-2}.intra .labels{display:none}
@media(max-width:1080px){.grid,.cards .grid{display:flex;flex-direction:column;gap:10px}.labels{display:none}svg,svg+small{display:block}.c2,.c3{border-top:1px solid #dce6e9;padding-top:8px}.c3:before{content:"与上次相比";font-weight:bold}header{display:contents}header a{order:-4}header small{order:-3}svg,svg+small{order:1}}
.cards .grid.labels{display:none}header small:empty{display:none}.cards .c0{order:-2}.cards svg,.cards svg+small{order:-1}.cards header a{font-size:18px}.cards article{margin:0}.cards .cell{margin-top:4px}.cards section{margin-top:10px}header small{overflow-wrap:anywhere}h1 span{display:inline-block;white-space:nowrap;margin-right:1em}
@media(max-width:600px){h1{font-size:17px}main{padding:12px}.grid{gap:5px}.c2,.c3{margin-top:8px}input{max-width:100%}}
@media print{body{background:white;font-size:10pt}nav,.labels,summary{display:none!important}article[hidden],.cards section,section,.grid{display:block!important}article{break-inside:avoid}p{break-inside:avoid}svg{max-width:250px}}
"""
JS = """
const el=s=>document.querySelector(s), rows=[...document.querySelectorAll('article')], section=el('section');
function update(){
 const key=el('#sort').value,f=el('#filter').value,q=el('#query').value.toLowerCase();
 let shown=0;
 [...rows].sort((a,b)=>['i','distance'].includes(key)?a.dataset[key]-b.dataset[key]:a.dataset[key].localeCompare(b.dataset[key],'zh')).forEach(r=>{
 r.hidden=!!((f&&!r.classList.contains(f))||!r.textContent.toLowerCase().includes(q));if(!r.hidden)shown++;section.appendChild(r)});
 el('output').textContent='已显示 '+shown+' / 共 '+rows.length;
}
el('nav').hidden=false;el('nav').oninput=update;
function mode(cards,all=false){el('main').classList.toggle('cards',cards);rows.forEach(r=>r.querySelector('details').open=all)}
el('#table').onclick=()=>{el('main').classList.remove('intra');mode(false)};el('#cards').onclick=()=>mode(true);el('#all').onclick=()=>mode(false,true);
el('#intra').onclick=()=>{mode(false);el('main').classList.toggle('intra')};
section.addEventListener('click',event=>{
 const article=event.target.closest('article');
 if(!article||event.target.closest('a,details,button')||window.getSelection().toString())return;
 const detail=article.querySelector('details');detail.open=!detail.open;
});
el('#reset').onclick=()=>{el('main').className='';mode(false);el('#query').value='';document.querySelectorAll('select').forEach(s=>s.selectedIndex=0);update()};
update();
"""
