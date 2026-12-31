"""PromQL-Abfragen der Eigenmetriken von Prometheus."""

from __future__ import annotations

from models import SelfQuery, ValueKind

_HEAD_CREATED_1H = "sum(increase(prometheus_tsdb_head_series_created_total[1h]))"
SELF_QUERIES = (
    SelfQuery("head_series_created_1h", "Neue Serien (letzte Stunde)", _HEAD_CREATED_1H, ValueKind.COUNT),
    SelfQuery(
        "head_series_churn_1h",
        "Churn (neue Serien der letzten Stunde je Head-Serie)",
        f"{_HEAD_CREATED_1H} / max(prometheus_tsdb_head_series)",
        ValueKind.RATIO,
    ),
    SelfQuery(
        "head_series_delta_24h", "Veraenderung der Head-Serien (24h)", "sum(delta(prometheus_tsdb_head_series[24h]))", ValueKind.COUNT
    ),
    SelfQuery(
        "samples_appended_rate", "Eingehende Samples", "sum(rate(prometheus_tsdb_head_samples_appended_total[5m]))", ValueKind.RATE
    ),
    SelfQuery("storage_blocks_bytes", "Blocks auf der Platte", "sum(prometheus_tsdb_storage_blocks_bytes)", ValueKind.BYTES),
    SelfQuery("storage_wal_bytes", "WAL auf der Platte", "sum(prometheus_tsdb_wal_storage_size_bytes)", ValueKind.BYTES),
    SelfQuery(
        "storage_retention_size_bytes", "Retention-Limit (Groesse)", "max(prometheus_tsdb_retention_limit_bytes) > 0", ValueKind.BYTES
    ),
    SelfQuery(
        "storage_used_ratio",
        "Belegung des Retention-Limits",
        "(sum(prometheus_tsdb_storage_blocks_bytes) + sum(prometheus_tsdb_wal_storage_size_bytes))"
        " / (max(prometheus_tsdb_retention_limit_bytes) > 0)",
        ValueKind.RATIO,
    ),
    SelfQuery(
        "compactions_failed_1d",
        "Fehlgeschlagene Compactions (24h)",
        "sum(increase(prometheus_tsdb_compactions_failed_total[1d]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "reloads_failed_1d",
        "Fehlgeschlagene Block-Reloads (24h)",
        "sum(increase(prometheus_tsdb_reloads_failures_total[1d]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "remote_write_failed_rate",
        "Remote-Write: fehlgeschlagene Samples",
        "sum(rate(prometheus_remote_storage_samples_failed_total[5m]))",
        ValueKind.RATE,
    ),
    SelfQuery(
        "remote_write_dropped_rate",
        "Remote-Write: verworfene Samples",
        "sum(rate(prometheus_remote_storage_samples_dropped_total[5m]))",
        ValueKind.RATE,
    ),
    SelfQuery(
        "remote_write_lag_seconds",
        "Remote-Write: Rueckstand",
        "max(prometheus_remote_storage_highest_timestamp_in_seconds)"
        " - max(prometheus_remote_storage_queue_highest_sent_timestamp_seconds)",
        ValueKind.SECONDS,
    ),
    SelfQuery(
        "notifications_dropped_rate",
        "Alertmanager: verworfene Benachrichtigungen",
        "sum(rate(prometheus_notifications_dropped_total[5m]))",
        ValueKind.RATE,
    ),
    SelfQuery(
        "notifications_errors_1h",
        "Alertmanager: Sendefehler (1h)",
        "sum(increase(prometheus_notifications_errors_total[1h]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "limit_exceeded_sample_1h",
        "sample_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrapes_exceeded_sample_limit_total[1h]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "limit_exceeded_body_size_1h",
        "body_size_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrapes_exceeded_body_size_limit_total[1h]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "limit_exceeded_label_1h",
        "label_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrape_pool_exceeded_label_limits_total[1h]))",
        ValueKind.COUNT,
    ),
    SelfQuery(
        "limit_exceeded_target_1h",
        "target_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrape_pool_exceeded_target_limit_total[1h]))",
        ValueKind.COUNT,
    ),
)
