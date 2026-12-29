"""Sequential scheduler. Only one instrument's full analysis is resident."""

import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import typer

from elliottwaver.brief import BriefRun
from elliottwaver.cli.daily import INDEX_NAMES, daily_config_path
from elliottwaver.cli.watchlists import Selection, expand, read
from elliottwaver.config import Settings, load_settings
from elliottwaver.errors import ElliottWaverError, InputError
from elliottwaver.multi_archive import Archive
from elliottwaver.multi_compare import compare
from elliottwaver.multi_index import compare_rows, extract
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import USSessionMode
from elliottwaver.schemas.multi_index import Batch, IndexRow, PeriodResult
from elliottwaver.util import digest
from elliottwaver.visualization.multi_index import text_report


@dataclass
class Period:
    state: str
    code: int = 0
    reason: str = ""
    brief: Brief | None = None
    run: BriefRun | None = None
    path: Path | None = None
    recap: tuple[str, ...] = ()


@dataclass
class Task:
    symbol: str
    cutoff: datetime
    refresh: bool = False
    periods: dict[str, Period] = field(default_factory=dict)

    progress: str = ""

    def show_period(self, frame: str):
        if not self.progress:
            return
        try:
            period = self.periods[frame]
            label = "日线" if frame == "1d" else frame
            note = {
                "INVALID": "无效代码",
                "FAILED": "失败",
                "UNPUBLISHED": "未发行，仅供阅读",
                "RECAP": "只读复盘",
                "AWAITING_BAR": "等待首栏",
                "CLOSED": "已休市",
            }.get(period.state, period.state)
            if period.state == "PUBLISHED" and period.path and period.brief:
                from elliottwaver.multi_index import wave
                from elliottwaver.visualization.brief_formatter import read_brief_report

                brief, _ = read_brief_report(period.path, expected_digest=period.brief.brief_digest)
                title = wave(brief.cards[0]).title if brief.cards else "暂无合格数法"
                mode = "已发行" if brief.mode == "LIVE" and not brief.retrospective else "回放"
                note = f"{title} · {brief.market_asof} · {brief.status} · {mode}"
            symbol = "".join(c for c in self.symbol if c.isprintable())
            typer.echo(f"{self.progress} · {symbol} · {label} · {note}", err=True)
        except Exception:
            # Optional terminal feedback cannot change a completed issuance.
            return

    def fail(self, frame: str, error: Exception, brief: Brief | None = None) -> int:
        expected = isinstance(error, ElliottWaverError)
        code = error.exit_code if expected else 1
        reason = error.code if expected else type(error).__name__
        self.periods[frame] = Period("UNPUBLISHED" if brief else "FAILED", code, reason, brief)
        self.show_period(frame)
        return code


def schedule(
    selection: Selection,
    settings: Settings,
    cutoff: datetime,
    *,
    refresh: bool = False,
    session: USSessionMode | None = None,
    interactive: bool = False,
) -> Iterator[Task]:
    from elliottwaver.cli.main import _automatic

    for n, symbol in enumerate(selection.origins, 1):
        task = Task(symbol, cutoff, refresh)
        if interactive:
            task.progress = f"{n}/{len(selection.origins)}"
        if symbol in selection.errors:
            task.periods["1d"] = Period("INVALID", 2, selection.errors[symbol])
            task.show_period("1d")
        else:
            try:
                _automatic(symbol, settings.model_copy(deep=True), session=session, task=task)
            except Exception as exc:
                # Bound a provider or local I/O failure to this instrument, never
                # serialize exception strings containing credentials or URLs.
                task.fail("15m" if "1d" in task.periods else "1d", exc)
        yield task
        del task


def project(task: Task, selection: Selection) -> IndexRow:
    periods = {}
    market = ""
    if task.symbol not in selection.errors:
        from elliottwaver.data.router import configured_instrument

        market = configured_instrument(task.symbol, {}).market
    for tf, item in task.periods.items():
        if item.brief:
            try:
                if item.run:
                    market = item.run.source.instrument.market
                periods.update(
                    extract(
                        item.brief,
                        item.run.prepared if item.run else None,
                        item.path,
                        item.state,
                        item.code,
                    )
                )
                if item.recap:
                    periods[tf].summary = list(item.recap)
                    background = item.run.background_prepared if item.run else None
                    if background and background.bars and "60m" not in periods:
                        # The hourly input can exist without enough history for a count.
                        tail = background.bars[-1]
                        periods["60m"] = PeriodResult(
                            timeframe="60m",
                            state="RECAP",
                            reason="仅有小时行情，背景判断不可用",
                            mode=item.brief.mode,
                            feed=item.brief.feed,
                            adjustment=item.brief.adjustment,
                            session=tail.session_date,
                            end=tail.end_at,
                            price=tail.close,
                            snapshot=background.snapshot_id,
                            as_of=item.brief.as_of,
                            evidence=periods[tf].evidence,
                        )
                continue
            except Exception as exc:
                item = Period("FAILED", 1, "摘要核验失败 · " + type(exc).__name__)
        periods[tf] = PeriodResult(
            timeframe=tf, state=item.state, code=item.code, reason=item.reason
        )
    return IndexRow(
        symbol=task.symbol,
        name=INDEX_NAMES.get(task.symbol, task.symbol),
        origins=selection.origins[task.symbol],
        market=market,
        periods=periods,
    )


def assemble(
    selection: Selection,
    rows: list[IndexRow],
    cutoff: datetime,
    mode: str,
    policy: str,
    previous: Batch | None = None,
    started: datetime | None = None,
) -> Batch:
    members = list(selection.origins)
    periods = [p for row in rows for p in row.periods.values()]
    code = 0
    if any(p.code for p in periods):
        code = 1 if any(p.archive and not p.code for p in periods) else 3
    if all(p.state == "INVALID" for p in periods):
        code = 2
    if previous and (
        previous.identity != selection.identity or previous.mode != mode or previous.cutoff > cutoff
    ):
        raise ValueError("前批身份或时钟不一致")
    compare_rows(rows, previous)
    return Batch(
        run_id=uuid4().hex,
        title=selection.title,
        identity=selection.identity,
        inputs=selection.inputs,
        selection_hash=digest(selection),
        members=members,
        rows=rows,
        groups={name: group.members for name, group in selection.groups.items()},
        panels=compare(rows, selection),
        config_hash=policy,
        mode=mode,
        cutoff=cutoff,
        started=started or cutoff,
        finished=datetime.now(UTC),
        exit_code=code,
        previous_id=previous.run_id if previous else None,
        previous_time=previous.cutoff if previous else None,
        added=[s for s in members if previous and s not in previous.members],
        removed=[s for s in previous.members if s not in members] if previous else [],
    )


def execute(
    tokens: list[str],
    config: Path | None,
    output_dir: Path | None,
    json_output: bool,
    refresh: bool,
    session: USSessionMode | None,
    cutoff: datetime,
) -> None:
    settings = load_settings(daily_config_path(config))
    if output_dir:
        settings = settings.model_copy(
            update={"output": settings.output.model_copy(update={"directory": output_dir})}
        )
    archive = Archive(settings.output.directory)
    selection = expand(tokens, read(config), settings)
    if not selection.origins:
        raise InputError("请添加自选指数")
    try:
        old = archive.latest(selection.identity, "LIVE", cutoff)
    except (OSError, KeyError, ValueError):
        old = None
        typer.echo("前批校验失败，暂停历史比较", err=True)
        history_failed = True
    else:
        history_failed = False
    rows = []
    interactive = not json_output and sys.stdout.isatty() and sys.stderr.isatty()
    if interactive:
        typer.echo(f"待处理 · {len(selection.origins)} 项", err=True)
    for task in schedule(
        selection, settings, cutoff, refresh=refresh, session=session, interactive=interactive
    ):
        rows.append(project(task, selection))
        if "15m" in task.periods and task.periods["15m"].state not in (
            "PUBLISHED",
            "FAILED",
            "UNPUBLISHED",
        ):
            task.show_period("15m")
        del task
    modes = {p.mode for r in rows for p in r.periods.values() if p.mode}
    mode = "LIVE" if modes <= {"LIVE"} else "FROZEN_DATA_REPLAY" if len(modes) == 1 else "混合来源"
    batch = assemble(
        selection, rows, cutoff, mode, settings.computation_hash, old if mode == "LIVE" else None
    )
    if history_failed:
        batch.history_error = "前批校验失败，无法比较"
        for row in rows:
            for p in row.periods.values():
                p.changes = [batch.history_error]
    try:
        folder = archive.install(batch)
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(batch.model_dump_json() if json_output else text_report(batch))
        typer.echo("汇总未安装 · " + type(exc).__name__, err=True)
        raise typer.Exit(3) from exc
    typer.echo(batch.model_dump_json() if json_output else text_report(batch))
    if mode == "LIVE" and not batch.exit_code:
        from elliottwaver.retention import after_publication

        after_publication(archive.root, settings, datetime.now(UTC))
    if mode == "LIVE":
        typer.echo(f"首页 {archive.root / 'index.html'}", err=json_output)
    typer.echo(f"存档 {folder / 'index.html'}", err=json_output)
    if batch.exit_code:
        raise typer.Exit(batch.exit_code)


def show(
    group: str | None,
    run: str | None,
    config: Path | None,
    output_dir: Path | None,
    json_output: bool,
) -> None:
    settings = load_settings(daily_config_path(config))
    archive = Archive(output_dir or settings.output.directory)
    if run:
        if group:
            raise InputError("批次和组名请仅指定一项")
        batch = archive.load(run)
    else:
        selection = expand([group] if group else [], read(config), settings)
        if group and not selection.groups:
            raise InputError("请使用 @组名")
        batch = archive.latest(selection.identity, "LIVE")
        if batch is None:
            raise InputError("暂无对应报告。已有批次 " + "、".join(list(archive.entries())[-10:]))
        if batch.selection_hash != digest(selection):
            typer.echo("清单已变化，尚未按新清单运行", err=True)
    from elliottwaver.decision_records import expired_record

    for row in batch.rows:
        for p in row.periods.values():
            if p.path and expired_record(settings.cache.directory, Path(p.path), p.archive):
                p.reason += " · 原报告已到期"
                p.path = ""
    typer.echo(batch.model_dump_json() if json_output else text_report(batch))
    typer.echo(
        f"清单 {batch.selection_hash[:12]} · {archive.folder(batch.run_id) / 'index.html'}",
        err=json_output,
    )
