import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from releases.comparison import PostgreSQLVersion


GROUPING_VERSION = "rules-2"
CATEGORY_LABELS = {
    "added": "추가 기능",
    "changed": "동작 변경",
    "deprecated": "폐기 예정",
    "removed": "제거 기능",
    "fixed": "버그 수정",
    "security": "보안 변경",
    "other": "기타 변경",
}


@dataclass(frozen=True)
class TopicRule:
    key: str
    area: str
    label: str
    pattern: re.Pattern


def topic_rule(key, area, label, expression):
    return TopicRule(key, area, label, re.compile(expression, re.IGNORECASE))


TOPIC_RULES = (
    topic_rule("security_auth", "security", "인증·권한·보안", r"\b(?:security|cve-|authenticat|authoriz|password|privilege|role|ssl|tls|scram|ldap|gssapi|kerberos)\w*"),
    topic_rule("logical_replication", "replication", "논리 복제", r"\b(?:logical replication|publication|subscription|logical decoding|replication slot)\b"),
    topic_rule("physical_replication", "replication", "물리 복제·대기 서버", r"\b(?:streaming replication|physical replication|standby|hot standby|synchronous replication)\b"),
    topic_rule("wal", "replication", "WAL·아카이빙", r"\b(?:wal|write-ahead|archive_command|archive_mode|wal sender|wal receiver)\w*"),
    topic_rule("backup_restore", "backup_recovery", "백업·복원", r"\b(?:backup|restore|pg_basebackup|pg_dump|pg_restore|base backup)\w*"),
    topic_rule("recovery", "backup_recovery", "복구·장애조치", r"\b(?:recovery|failover|point-in-time|pitr|replay)\w*"),
    topic_rule("vacuum", "maintenance", "VACUUM·정리", r"\b(?:vacuum|autovacuum|freeze|bloat)\w*"),
    topic_rule("planner", "performance", "쿼리 플래너·옵티마이저", r"\b(?:planner|optimizer|query plan|execution plan|cost estimate|join order)\w*"),
    topic_rule("parallel_query", "performance", "병렬 처리", r"\bparallel(?:ism| query| worker)?\b"),
    topic_rule("statistics", "performance", "통계·ANALYZE", r"\b(?:statistics|analyze|selectivity|cardinality)\w*"),
    topic_rule("indexing", "indexing", "인덱스", r"\b(?:index|b-tree|btree|gin|gist|sp-gist|brin|hash index)\w*"),
    topic_rule("partitioning", "storage", "테이블 파티셔닝", r"\bpartition\w*"),
    topic_rule("copy", "sql", "COPY·데이터 입출력", r"\bcopy\b"),
    topic_rule("merge_cte", "sql", "MERGE·CTE·집합 쿼리", r"\b(?:merge|with recursive|cte|common table expression|union(?: all)?|set operation)\b"),
    topic_rule("transactions_concurrency", "performance", "트랜잭션·동시성", r"\b(?:transaction|serializable|concurrent|race condition|commit timestamp|clog)\w*"),
    topic_rule("triggers_rules", "sql", "트리거·규칙 시스템", r"\b(?:trigger|rule action|rule qualification|rewrite rule|event trigger)\w*"),
    topic_rule("generated_columns", "sql", "생성 컬럼", r"\bgenerated column\w*"),
    topic_rule("text_search_locale", "sql", "문자열·전문 검색·로케일", r"\b(?:text search|dictionary|ispell|hunspell|snowball|stemmer|lexeme|unicode|hangul|normalization|string processing|collation|locale)\w*"),
    topic_rule("xml", "sql", "XML 처리", r"\b(?:xml|xpath)\w*"),
    topic_rule("procedural_languages", "extensions", "프로시저 언어", r"\b(?:pl/pgsql|pl/python|pl/tcl|pl/perl|pltcl|plpython)\w*"),
    topic_rule("build_platform", "compatibility", "빌드·운영체제 호환성", r"\b(?:build|compile|compiler|meson|llvm|jit|arm64|windows|macos|bsd|solaris|libxml|libsanitizer|tcl 9)\w*"),
    topic_rule("process_memory_stability", "administration", "프로세스·메모리 안정성", r"\b(?:crash|panic|assertion failure|out-of-memory|memory leak|memory safety|buffer overread|null-pointer|process startup|process exit|shared memory|semaphore|valgrind)\w*"),
    topic_rule("temporary_tables", "storage", "임시 테이블", r"\btemporary table\w*"),
    topic_rule("notifications", "administration", "NOTIFY·세션 알림", r"\bnotify\w*"),
    topic_rule("json", "sql", "JSON·JSONB", r"\bjsonb?\w*"),
    topic_rule("data_types", "sql", "데이터 타입", r"\b(?:data type|datatype|collation|encoding|timestamp|numeric|array|range type|enum)\w*"),
    topic_rule("sql_functions", "sql", "SQL 함수·표현식", r"\b(?:function|procedure|aggregate|operator|expression|window function)\w*"),
    topic_rule("ddl", "sql", "DDL·스키마 객체", r"\b(?:create table|alter table|drop table|schema|constraint|foreign key|view|materialized view)\b"),
    topic_rule("configuration", "administration", "서버 설정", r"\b(?:configuration|config|parameter|setting|guc|postgresql\.conf)\w*"),
    topic_rule("logging_monitoring", "administration", "로그·모니터링", r"\b(?:log|logging|monitor|statistics view|pg_stat|explain)\w*"),
    topic_rule("client_tools", "client_tools", "클라이언트 도구", r"\b(?:psql|libpq|pgbench|createdb|createuser|dropdb|reindexdb|vacuumdb)\w*"),
    topic_rule("extensions", "extensions", "확장 모듈", r"\b(?:extension|contrib|postgres_fdw|foreign data wrapper|fdw)\w*"),
    topic_rule("storage", "storage", "저장공간·테이블", r"\b(?:storage|heap|table space|tablespace|toast|page|relation|tuple)\w*"),
    topic_rule("compatibility", "compatibility", "호환성·업그레이드", r"\b(?:compatib|incompatib|upgrade|migration|no longer|deprecated|removed)\w*"),
)


def normalized_section_key(title):
    value = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return value[:80] or "general"


def classify_topic(item):
    haystack = f"{item.section.title}\n{item.text}"
    for rule in TOPIC_RULES:
        if rule.pattern.search(haystack):
            return rule
    section_key = normalized_section_key(item.section.title)
    return TopicRule(f"section-{section_key}", "other", item.section.title[:120], re.compile(r"$^"))


def importance_for(category, area):
    if category in {"security", "removed", "deprecated"}:
        return 3
    if category in {"added", "changed"} or area in {"security", "replication", "backup_recovery", "compatibility"}:
        return 2
    return 1


def build_group_specs(items):
    buckets = defaultdict(list)
    for item in items:
        topic = classify_topic(item)
        buckets[(item.change_type, topic.key, topic.area, topic.label)].append(item)

    specs = []
    for (category, topic_key, area, label), grouped_items in buckets.items():
        versions = sorted(
            {item.snapshot.release.version for item in grouped_items},
            key=lambda value: PostgreSQLVersion.parse(value),
        )
        specs.append(
            {
                "category": category,
                "area": area,
                "topic_key": topic_key,
                "title": f"{label} · {CATEGORY_LABELS.get(category, category)}",
                "importance": importance_for(category, area),
                "versions": versions,
                "items": grouped_items,
            }
        )
    return sorted(specs, key=lambda spec: (-spec["importance"], spec["category"], spec["area"], spec["topic_key"]))


def source_digest(items):
    payload = "\n".join(f"{item.pk}:{item.item_sha256}" for item in sorted(items, key=lambda item: item.pk))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def grouping_counts(specs):
    return (
        dict(sorted(Counter(spec["category"] for spec in specs).items())),
        dict(sorted(Counter(spec["area"] for spec in specs).items())),
    )
