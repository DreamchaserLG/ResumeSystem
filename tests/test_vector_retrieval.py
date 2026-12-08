"""Regression tests for classifying job references and slicing source ranges."""
from unittest.mock import Mock

from app.core import vector_retrieval
from app.core.job_match_score import (
    content_score_cap, education_criterion, evidence_score, experience_criterion, semantic_breakdown, semantic_evidence,
    semantic_support, skill_pattern, verified_mention,
)
from app.core.job_skills import infer_duty_skills
from app.core.vector_index import DEGREES, MAX_TOKENS, OVERLAP_TOKENS, job_requirements, make_chunks
from app.core.vector_retrieval import fuse, rank_lane


def test_reference_keeps_source_items_separate_and_qualifications_unconfirmed():
    source, requirements = job_requirements({
        "title": "演示医师",
        "jd": "参与门诊；管理住院患者。",
        "requirements": "掌握病历书写。\n执业注册范围由医院核验。",
        "required_skills": ["Go 或 Java", "加分项：Docker"],
        "reference": {
            "scopes": ["work"],
            "keywords": {"参与门诊;管理住院患者": ["门诊", "住院"]},
        },
    }, {})
    assert source == "reference"
    assert [item.kind for item in requirements] == [
        "duty", "qualification", "qualification_check", "skill", "skill",
    ]
    assert requirements[0].terms == ("门诊", "住院")
    assert requirements[0].scopes == requirements[1].scopes == ("work",)
    assert requirements[2].query is None and requirements[2].minimum is None
    assert (requirements[3].terms, requirements[3].weight) == (("go", "java"), 2)
    assert (requirements[4].terms, requirements[4].weight) == (("docker",), 1)


class CharacterTokenizer:
    def __call__(self, value, *, add_special_tokens=True, return_offsets_mapping=False, **_):
        if return_offsets_mapping:
            return {"offset_mapping": [(index, index + 1) for index in range(len(value))]}
        return {"input_ids": range(len(value) + (2 if add_special_tokens else 0))}


def test_long_work_source_keeps_tail_and_only_forced_windows_overlap():
    span = "职责" * 620
    rows = [{
        "kind": "work", "employment_type": "internship", "part_no": 1, "span_no": 8,
        "field_key": "work.description", "span_kind": "text", "start_offset": 10, "value": span,
    }, {
        "kind": "work", "employment_type": "internship", "part_no": 2, "span_no": 9,
        "field_key": "work.description", "span_kind": "text", "start_offset": 5, "value": "后续成果",
    }]
    chunks = list(make_chunks(CharacterTokenizer(), rows))
    windows = [part for chunk in chunks for part in chunk.fragments if part.span_no == 8]
    assert all(chunk.token_count <= MAX_TOKENS and chunk.kind == "internship" for chunk in chunks)
    assert windows[0].start == 10
    assert windows[-1].start + len(windows[-1].value) == 10 + len(span)
    assert all(a.start + len(a.value) - b.start == OVERLAP_TOKENS for a, b in zip(windows, windows[1:]))
    assert sum(part.span_no == 9 for chunk in chunks for part in chunk.fragments) == 1


def test_UT_S04_03_ability_chunk_rechecks_actual_token_budget():
    from scripts.backfill_retrieval import split_ability_text

    class BoundaryTokenizer(CharacterTokenizer):
        def __call__(self, value, *, add_special_tokens=True, return_offsets_mapping=False, **kwargs):
            result = super().__call__(value, add_special_tokens=add_special_tokens,
                                      return_offsets_mapping=return_offsets_mapping, **kwargs)
            if add_special_tokens and value.endswith("结"):
                result["input_ids"] = range(len(result["input_ids"]) + 1)
            return result

    tokenizer = BoundaryTokenizer()
    original = "始" + "结" * 509 + "识" * 401 + "尾"
    chunks = split_ability_text(tokenizer, original)
    assert len(chunks) == 2
    assert all(len(tokenizer(part)["input_ids"]) <= MAX_TOKENS for part in chunks)
    assert chunks[0][-OVERLAP_TOKENS:] == chunks[1][:OVERLAP_TOKENS]
    assert chunks[0] + chunks[1][OVERLAP_TOKENS:] == original
    assert split_ability_text(tokenizer, "短文本") == ["短文本"]


def test_rrf_uses_ranks_and_preserves_ties_between_equal_evidence():
    vector = rank_lane({(1, 1): {"relevance": 0.8}, (2, 1): {"relevance": 0.8},
                        (3, 1): {"relevance": 0.7}}, {1: 1})
    keywords = rank_lane({(2, 1): {"relevance": 1}}, {1: 1})
    assert vector[1] == vector[2]
    assert fuse([vector, keywords]) == [2, 1, 3]



def test_evidence_formula_matches_review_example_and_keeps_missing_weight():
    requirements = [
        {"kind": "duty", "weight": 3, "requirement_no": 1},
        {"kind": "duty", "weight": 2, "requirement_no": 2},
        {"kind": "skill", "weight": 2, "requirement_no": 3, "mandatory": True, "original_text": "Go"},
        {"kind": "skill", "weight": 2, "requirement_no": 4, "mandatory": True, "original_text": "Kafka"},
        {"kind": "skill", "weight": 1, "requirement_no": 5, "mandatory": False, "original_text": "Docker"},
        {"kind": "degree", "weight": 1, "requirement_no": 6},
    ]
    evidence = {1: {"work": .8}, 2: {"work": .6}}
    result = evidence_score(requirements, evidence, {3: 1, 5: 1}, "meets_requirement")
    assert (result["education"], result["semantic"], result["skill"]) == (100, 89.90, 48)
    assert abs(result["total"] - 81.735) < .01
    assert result["missing_required_skills"] == ["Kafka"]
    assert evidence_score(requirements, evidence, {}, "below_requirement", degree_gap=2)["education"] == 20
    assert evidence_score(requirements, evidence, {}, "below_requirement", degree_gap=1)["education"] == 50
    assert evidence_score(requirements, evidence, {}, "unverified")["education"] == 50
    assert semantic_evidence(-0.2) == semantic_evidence(None) == semantic_evidence(float("nan")) == 0
    assert semantic_evidence(1.01) == 1


def test_semantic_coverage_and_continuous_experience():
    requirements = [
        {"kind": "duty", "weight": 1, "requirement_no": 1},
        {"kind": "qualification", "weight": 1, "requirement_no": 2},
        {"kind": "months", "minimum": 36, "requirement_no": 3},
    ]
    assert experience_criterion("具备 3 年及以上相关工作经验") == (36, "具备 3 年及以上相关工作经验")
    assert experience_criterion("本科及以上学历，3 年以内优先") is None
    assert semantic_support(.3) == 0 and semantic_support(.7) == .95
    single, _, _ = semantic_breakdown(requirements, {1: {"work": .9, "internship": .8}})
    assert single == .5
    complete = {1: {"work": .75}, 2: {"project": .75}}
    solid = evidence_score(requirements, complete, {}, "not_required", work_months=48)
    weak = evidence_score(requirements, complete, {}, "not_required", work_months=12)
    assert solid["total"] > 90
    assert solid["experience"] > weak["experience"]
    assert weak["total"] < solid["total"]


def test_lexical_skill_requires_an_affirmative_term():
    pattern = skill_pattern(["Go", "Golang", "商业招商"])
    assert verified_mention(pattern, "使用 Go 开发") == "go"
    assert verified_mention(pattern, "负责商业招商") == "商业招商"
    assert verified_mention(pattern, "不会 Go，熟悉 Java") is None
    assert verified_mention(pattern, "无商业招商经验") is None
    assert verified_mention(pattern, "熟悉 Django") is None


def test_soft_degree_and_duty_skills_preserve_explicit_evidence():
    assert education_criterion("本科及以上学历，硕士优先", DEGREES) == (2, "本科及以上")
    assert education_criterion("学历不限", DEGREES) is None
    catalog = {
        "Python": (1, {"python", "python3"}),
        "Kubernetes": (2, {"k8s", "kubernetes"}),
        "Java": (3, {"java"}),
        "C": (4, {"c", "c语言"}),
    }
    assert infer_duty_skills(catalog, "使用 Python3 和 K8s；负责 C 端 JavaScript 项目；不要求 Java") == {
        "Python": ("python", "python3"), "Kubernetes": ("k8s", "kubernetes"),
    }


def test_evidence_outside_recall_is_not_reported_missing(monkeypatch):
    requirements = [{"requirement_no": 1, "kind": "role", "mandatory": False, "weight": 1}]
    pool = [{"id": ident, "version_id": ident, "indexed": True} for ident in (1, 2, 3)]
    monkeypatch.setattr(vector_retrieval, "current_job", lambda *_: ("jd", requirements))
    monkeypatch.setattr(vector_retrieval, "candidate_pool", lambda *_: pool)
    monkeypatch.setattr(vector_retrieval, "skill_hits", lambda *_: {})
    monkeypatch.setattr(vector_retrieval, "experience_content_lengths", lambda *_: {1: 16, 2: 420})
    monkeypatch.setattr(vector_retrieval, "RECALL_DEPTH", 1)
    session = Mock()
    session.execute.return_value.mappings.return_value = [
        {"lane": "vector", "application_id": ident, "requirement_no": 1, "relevance": score,
         "type_scores": {"work":score}}
        for ident, score in ((1, .9), (2, .8), (3, -.2))
    ]
    result = vector_retrieval.retrieval(session, [1], 1)
    assert result["order"] == [2, 1, 3]
    candidates = result["candidates"]
    assert candidates[1]["score"]["total"] == 20.33
    assert candidates[2]["score"]["total"] == candidates[2]["score"]["total_before_content_cap"]
    assert candidates[2]["status"] == "evidence_outside_recall"
    assert candidates[2]["has_evidence"] and not candidates[2]["in_recall_pool"]
    assert candidates[3]["status"] == "no_evidence" and not candidates[3]["has_evidence"]


def test_content_ceiling_does_not_raise_weak_matches_or_change_components():
    requirements = [{"requirement_no": 1, "kind": "role", "weight": 1}]
    full = evidence_score(requirements, {1: {"project": .9}}, {}, "not_required", experience_chars=420)
    sparse = evidence_score(requirements, {1: {"project": .9}}, {}, "not_required", experience_chars=39)
    low = evidence_score(requirements, {}, {}, "not_required", experience_chars=80)
    assert full["total"] == full["total_before_content_cap"]
    assert sparse["total"] == 27.7 and sparse["semantic"] == full["semantic"]
    assert low["total"] == 35 and low["content_cap"] == 40
    assert [content_score_cap(chars) for chars in (0, 30, 80, 150, 260, 420, 700)] == [15, 25, 40, 60, 82, 100, 100]
