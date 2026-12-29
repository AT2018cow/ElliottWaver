"""Private geometry reuse trial. Included only in isolated benchmark copies."""

from elliottwaver import analysis_cache
from elliottwaver.engine.zigzag import ZigZagResult, extract
from elliottwaver.schemas.market import Contract
from elliottwaver.util import digest


class Prefix(Contract):
    size: int
    identity: str
    facts: tuple[ZigZagResult, ...]


def geometry(bundle, n):
    # observed_at is re-evaluated on the complete new prefix, including raw.
    def series(rows):
        return [bar.model_dump(mode="json", exclude={"observed_at"}) for bar in rows[:n]]

    last = bundle.bars[n - 1]
    return digest(
        [
            series(bundle.bars),
            series(bundle.raw_bars),
            [t for t in bundle.expected_bar_starts if t <= last.start_at],
            [d for d in bundle.sessions if d <= last.session_date],
            bundle.no_trade_intervals,
            bundle.us_halts,
            bundle.factors,
        ]
    )


def calculate_scales(req, bundle, settings, scales, atr, live, scope):
    n = len(bundle.bars)
    logger = analysis_cache._LOG
    key = digest(
        [
            analysis_cache._runtime(),
            scope,
            req.mode,
            bundle.instrument,
            bundle.timeframe,
            req.start,
            req.anchor,
            req.anchor_at,
            bundle.bars[0].start_at,
            bundle.bars[-1].session_date,
            bundle.provenance.feed,
            bundle.provenance.adjustment,
            bundle.provenance.price_coordinate_id,
            scales,
            live,
        ]
    )
    store = analysis_cache.Store(analysis_cache.directory(settings))

    def run(old=None):
        return tuple(
            extract(
                bundle.bars,
                atr,
                s,
                bundle.instrument.tick_size,
                prefix_availability=True,
                receipt_bars=bundle.raw_bars if live else None,
                record_conflicts=True,
                previous=(old.size, old.facts[i]) if old else None,
            )
            for i, s in enumerate(scales)
        )

    try:
        old = Prefix.model_validate_json(store.read(key))
        if (
            not 1 <= old.size <= n
            or geometry(bundle, old.size) != old.identity
            or len(old.facts) != len(scales)
        ):
            raise ValueError("different prefix")
        rows = run(old)
        logger.debug("Rebound %s %d/%d", bundle.timeframe, old.size, n)
        if old.size == n:
            return rows
    except (OSError, ValueError, IndexError, KeyError):
        logger.debug("Cold prefix %d", n)
        rows = run()
    try:
        store.write(
            key, Prefix(size=n, identity=geometry(bundle, n), facts=rows).model_dump_json().encode()
        )
    except OSError:
        pass
    return rows
