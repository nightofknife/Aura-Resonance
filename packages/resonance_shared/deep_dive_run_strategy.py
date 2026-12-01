"""Movement strategies shared by the Deep Dive UI and PC task."""

ENCOUNTER_THEN_INSPIRATION = 'encounter_then_inspiration'
SCORE = 'score'
SPEEDRUN = 'speedrun'
RUN_STRATEGY_LABELS = {
    ENCOUNTER_THEN_INSPIRATION: '刷灵感',
    SCORE: '刷分',
    SPEEDRUN: '速通',
}


def normalize_run_strategy(strategy: str) -> str:
    if not isinstance(strategy, str):
        raise ValueError('未知的识海深潜运行策略')
    # Older planned-run callers could supply these offline strategies, but
    # live play always used the inspiration strategy.
    if strategy in ('chase', 'inspiration'):
        return ENCOUNTER_THEN_INSPIRATION
    if strategy not in RUN_STRATEGY_LABELS:
        raise ValueError('未知的识海深潜运行策略')
    return strategy
