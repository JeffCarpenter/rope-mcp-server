import stats
import stats_summary


def run():
    return stats.STATUS_PREFIX + stats_summary.summary()
