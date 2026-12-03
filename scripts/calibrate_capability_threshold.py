"""Calibrate ability search with local embeddings and trusted, active resume skill evidence."""
import hashlib
import json
import random
import re
from collections import defaultdict

from sqlalchemy import text

from app.core.db import owner_engine
from app.core.extraction import masked, norm
from app.core.query_embedding import encode_queries
from app.core.screening import _trusted
from app.core.semantic_search import (
    CAPABILITY_THRESHOLD, NON_CAPABILITY_QUERY, capability_aliases, capability_catalog,
    capability_scores, explicit_capability_matches, select_capability_matches,
)


DESCRIPTIONS = {
    "database": ("设计索引和事务隔离并分析慢查询", "搭建关系型数据存储和备份恢复方案"),
    "recruiting": ("编写招聘画像并做结构化面试", "做人才寻访与录用沟通"),
    "employee_relations": ("处理劳动争议并协助员工申诉", "协调入离职面谈和员工日常沟通"),
    "total_rewards": ("设计奖金机制和职级薪资带宽", "建立绩效考评和调薪激励机制"),
    "talent_development": ("搭建继任梯队和干部培养体系", "制定培训计划并开展人才盘点"),
    "legal_compliance": ("审核合作协议并评估监管风险", "处理合同纠纷和公司治理事项"),
    "finance_accounting": ("编制合并报表及财务预算", "执行成本核算和资金风险审查"),
    "frontend": ("实现交互网页和响应式组件", "构建浏览器端界面与状态管理"),
    "backend": ("开发业务接口和服务端应用", "编写服务端鉴权及数据访问逻辑"),
    "analytics": ("从业务指标中识别异常并输出报告", "分析数据并制作经营可视化图表"),
    "testing": ("设计软件回归用例并跟踪缺陷", "进行接口自动化验证和故障复现"),
    "deployment": ("部署服务并维护容器发布环境", "配置服务器监控和上线回滚"),
    "data_engineering": ("建设数据仓库和批量数据管道", "维护数据清洗转换与离线作业"),
    "distributed": ("设计跨节点协同和一致性方案", "建设高并发分布式服务与故障切换"),
    "machine_learning": ("训练分类模型并验证泛化能力", "搭建学习算法训练和推理流程"),
    "business_operations": ("跟踪门店运营指标并推动改进", "分析用户留存并策划运营活动"),
    "logistics": ("统筹运输仓储并预测库存周转", "管理供应商交付及采购计划"),
    "project_delivery": ("跟进项目里程碑和验收交付", "协调跨部门排期和项目风险"),
    "clinical_research": ("推进临床试验入组和病例随访", "管理受试者数据并执行试验方案"),
    "drug_discovery": ("药物候选分子筛选和构效研究", "开展靶点验证与先导化合物优化"),
    "lab_methods": ("检测样品并维护实验室仪器", "进行实验样本制备与方法验证"),
    "biomanufacturing": ("放大培养纯化工艺并监控批次", "开发生物制品生产的上下游工艺"),
    "regulatory_quality": ("准备药品注册及质量体系审计", "跟踪偏差调查和监管文件提交"),
}
UNRELATED = (
    "邮政编码", "通勤距离", "期望工作城市", "联系地址", "电话号码", "到岗日期",
    "附件原文件", "邮箱账号", "个人主页链接", "户籍所在地", "工作地点", "简历页码",
    "姓名拼写", "岗位编号", "面试时间几点", "下周是否有空", "候选人所在地", "日历提醒",
)


def collect_cases(connection, catalog):
    rows = connection.execute(text(f"""
        WITH active AS (
            SELECT DISTINCT active_version_id AS version_id FROM application
            WHERE deleted_at IS NULL AND active_version_id IS NOT NULL
        )
        SELECT DISTINCT k.skill_id,k.version_id,k.parent_record_no,sr.text_norm
        FROM active a JOIN resume_skill k ON k.version_id=a.version_id
        LEFT JOIN resume_search_record sr ON sr.version_id=k.version_id
          AND sr.record_no=k.parent_record_no AND sr.policy_version=(SELECT policy_version FROM search_state WHERE singleton)
        WHERE {_trusted("k", "skill.name")}
    """)).all()
    observed = {row.skill_id for row in rows}
    aliases = defaultdict(set)
    for identifier, alias in connection.execute(text("SELECT skill_id,alias_normalized FROM skill_alias")):
        if identifier in observed and alias:
            aliases[identifier].add(norm(alias))
    labels = {int(item["code"][6:]): item["phrases"][0] for item in catalog if item["code"].startswith("skill:")}
    patterns = {
        identifier: re.compile("|".join(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
                                       for term in sorted(aliases[identifier] | {labels[identifier]}, key=lambda term: (-len(term), term))))
        for identifier in observed
    }
    records = defaultdict(set)
    by_skill = defaultdict(list)
    for identifier, version, record, content in rows:
        if content:
            records[version, record].add(identifier)
            by_skill[identifier].append((version, record, content))

    cases = {}
    for identifier in sorted(observed):
        for alias in sorted(aliases[identifier] - {labels[identifier]}):
            if len(alias) > 1:
                cases.setdefault(("alias", alias), set()).add(f"skill:{identifier}")
        examples = set()
        # Use a deterministic per-skill sample of approved work/project text.
        entries = sorted(by_skill[identifier], key=lambda row: hashlib.sha256(f"{identifier}:{row[0]}:{row[1]}".encode()).digest())
        for version, record, content in entries:
            mention = patterns[identifier].search(content)
            if mention is None:
                continue
            fragment = masked(content[max(0, mention.start() - 24):mention.end() + 28]).strip(" ,，。;；:：")
            if "█" in fragment or len(fragment) - len(mention[0]) < 12:
                continue
            relevant = {f"skill:{other}" for other in records[version, record] if patterns[other].search(fragment)}
            cases.setdefault(("context", fragment), set()).update(relevant)
            examples.add(fragment)
            if len(examples) == 2:
                break
    codes = {label["code"] for label in catalog}
    for code, phrases in DESCRIPTIONS.items():
        if code in codes:
            for phrase in phrases:
                cases["description", norm(phrase)] = {code}
    for query in UNRELATED:
        cases["unrelated", norm(query)] = set()
    return cases, len(observed)


def split_cases(cases):
    grouped = defaultdict(list)
    for key in sorted(cases):
        grouped[key[0]].append(key)
    train, holdout = [], []
    for entries in grouped.values():
        random.Random(20261125).shuffle(entries)
        cut = max(1, len(entries) // 4)
        holdout.extend(entries[:cut])
        train.extend(entries[cut:])
    return train, holdout


def evaluate(keys, cases, scores, threshold, overrides=None):
    true_positive = false_positive = false_negative = 0
    unrelated = unrelated_hits = 0
    for key in keys:
        expected = cases[key]
        phrase = key[1]
        items = (overrides[phrase] if overrides is not None and phrase in overrides
                 else select_capability_matches(scores[phrase], threshold))
        predicted = {item["code"] for item in items}
        true_positive += len(predicted & expected)
        false_positive += len(predicted - expected)
        false_negative += len(expected - predicted)
        if not expected:
            unrelated += 1
            unrelated_hits += bool(predicted)
    return {
        "precision": true_positive / max(1, true_positive + false_positive),
        "recall": true_positive / max(1, true_positive + false_negative),
        "f1": 2 * true_positive / max(1, 2 * true_positive + false_positive + false_negative),
        "unrelated_false_positive_rate": unrelated_hits / max(1, unrelated),
    }


def main():
    with owner_engine.connect() as connection:
        catalog = capability_catalog(connection)
        cases, observed = collect_cases(connection, catalog)
        applications = connection.execute(text("SELECT count(*) FROM application WHERE deleted_at IS NULL")).scalar_one()
        aliases = capability_aliases(connection)
    if not observed or not any(kind == "context" for kind, _ in cases):
        raise SystemExit("No active resume skill evidence to calibrate")
    train, holdout = split_cases(cases)
    signature = sorted({phrase for label in catalog for phrase in label["phrases"]})
    catalog_vectors = {key: json.loads(value) for key, value in encode_queries(signature, lane="catalog", timeout=120).items()}
    query_phrases = {phrase: norm(aliases.get(phrase, phrase)) for _, phrase in cases}
    queries = sorted(set(query_phrases.values()) - set(signature))
    print(f"Scoring {len(cases)} queries from {applications} applications and {observed} observed skills", flush=True)
    query_vectors = dict(catalog_vectors)
    for offset in range(0, len(queries), 32):
        batch = queries[offset:offset + 32]
        vectors = encode_queries(batch, lane="background", timeout=90)
        query_vectors.update((key, json.loads(value)) for key, value in vectors.items())
        print(f"Embedded {offset + len(batch)}/{len(queries)} evaluation phrases", flush=True)
    scores = {phrase: capability_scores(catalog, query_vectors[canonical], catalog_vectors)
              for phrase, canonical in query_phrases.items()}
    trials = [(threshold / 100, evaluate(train, cases, scores, threshold / 100)) for threshold in range(1, 101)]
    threshold, train_metrics = max((trial for trial in trials if trial[0] != .50), key=lambda trial: (
        trial[1]["f1"], -trial[1]["unrelated_false_positive_rate"], trial[1]["precision"], trial[0]))
    overrides = {}
    for phrase in query_phrases:
        exact = explicit_capability_matches(catalog, aliases, phrase)
        if exact or NON_CAPABILITY_QUERY.fullmatch(phrase):
            overrides[phrase] = exact
    print(json.dumps({
        "applications": applications, "observed_skills": observed, "catalog_size": len(catalog),
        "samples_by_type": {kind: sum(key[0] == kind for key in cases) for kind in sorted({key[0] for key in cases})},
        "training_count": len(train), "holdout_count": len(holdout),
        "threshold": threshold, "training": train_metrics, "holdout": evaluate(holdout, cases, scores, threshold),
        "baseline_holdout": evaluate(holdout, cases, scores, .50),
        "previous_runtime_holdout": evaluate(holdout, cases, scores, CAPABILITY_THRESHOLD),
        "new_runtime_holdout": evaluate(holdout, cases, scores, CAPABILITY_THRESHOLD, overrides),
        "holdout_runtime_threshold": CAPABILITY_THRESHOLD,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
