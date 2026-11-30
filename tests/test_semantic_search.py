import json
import re
from unittest.mock import MagicMock, patch

from app.core.query_embedding import EmbeddingUnavailable
from app.core.semantic_search import CAPABILITY_THRESHOLD, _catalog_vectors, match_capabilities, role_pattern, search_applications


def test_bilingual_hr_aliases_use_word_boundaries_and_share_query_vector():
    pattern = role_pattern("人力")
    assert role_pattern("hrbp") == role_pattern("human resources") == pattern
    assert all(re.search(pattern, title) for title in ("海外hrd", "human resources manager", "高级hrbp", "集团人事"))
    assert not re.search(pattern, "thread programmer")
    session = MagicMock()
    lexical, dense = session.execute.return_value.scalars.return_value.all, [2]
    lexical.side_effect = [[1], dense] * 4
    with patch("app.core.semantic_search.encode_queries", side_effect=lambda values, **_: {values[0]: "[1]"}) as encode:
        for query in ("人力", "HR", "HRBP", "Human Resources"):
            ids, degraded = search_applications(session, "SELECT 1", query, set(), {})
            assert not degraded and ids == [1, 2]
            assert session.execute.call_args.args[1]["search_pattern"] == pattern
        assert len({tuple(call.args[0]) for call in encode.call_args_list}) == 1


def test_embedding_outage_falls_back_to_permitted_lexical_search():
    session = MagicMock()
    session.execute.return_value.scalars.return_value.all.return_value = [7]
    with patch("app.core.semantic_search.encode_queries", side_effect=EmbeddingUnavailable):
        ids, degraded = search_applications(session, "SELECT 1", "HR", {("profile.name", "search")}, {})
    assert degraded and ids == [7]
    assert session.execute.call_count == 1
    assert "p.name" not in str(session.execute.call_args.args[0])


def test_structured_name_match_skips_query_encoding():
    session = MagicMock()
    session.execute.return_value.scalars.return_value.all.return_value = [3, 9]
    with patch("app.core.semantic_search.encode_queries") as encode:
        ids, degraded = search_applications(session, "SELECT 1", "李", {("profile.name", "search")}, {})
    assert not degraded and ids == [3, 9]
    assert "p.name ILIKE" in str(session.execute.call_args.args[0])
    encode.assert_not_called()


def test_capability_threshold_includes_boundary_and_discards_lower_scores():
    session = MagicMock()
    session.execute.side_effect = [
        MagicMock(**{"mappings.return_value.all.return_value": []}),
        MagicMock(**{"mappings.return_value.all.return_value": [
            {"code": "top_group", "name": "能力一"}, {"code": "boundary_group", "name": "能力二"},
            {"code": "below_group", "name": "能力三"},
        ]}),
        MagicMock(**{"all.return_value": []}),
    ]
    scores = {"能力一": CAPABILITY_THRESHOLD + .09, "能力二": CAPABILITY_THRESHOLD, "能力三": CAPABILITY_THRESHOLD - .00001}
    _catalog_vectors.cache_clear()
    with patch("app.core.semantic_search.encode_queries", side_effect=lambda values, **_: {
        value: json.dumps([1 if value == "query" else scores.get(value, 0)]) for value in values
    }) as encode:
        result = match_capabilities(session, "query")
    assert result["threshold"] == CAPABILITY_THRESHOLD
    assert [item["code"] for item in result["items"]] == ["top_group", "boundary_group"]
    assert encode.call_args_list[0].kwargs["lane"] == "catalog"
    assert encode.call_args_list[1].args == (["query"],)
    _catalog_vectors.cache_clear()


def test_capability_outage_uses_dictionary_without_a_vector_score():
    session = MagicMock()
    session.execute.side_effect = [
        MagicMock(**{"mappings.return_value.all.return_value": []}),
        MagicMock(**{"mappings.return_value.all.return_value": [
            {"code": "finance", "name": "财务分析"}, {"code": "sales", "name": "销售能力"},
        ]}),
        MagicMock(**{"all.return_value": []}),
    ]
    with patch("app.core.semantic_search.encode_queries", side_effect=EmbeddingUnavailable):
        result = match_capabilities(session, "财务")
    assert result["mode"] == "dictionary"
    assert result["items"] == [{"code": "finance", "name": "财务分析", "similarity": None}]


def test_skill_alias_is_exact_and_filters_by_skill_id():
    session = MagicMock()
    session.execute.side_effect = [
        MagicMock(**{"mappings.return_value.all.return_value": [{"code": "skill:3", "name": "Python"}]}),
        MagicMock(**{"mappings.return_value.all.return_value": [{"code": "custom_python", "name": "python"}]}),
        MagicMock(**{"all.return_value": [("python3", "Python")]}),
    ]
    with patch("app.core.semantic_search.encode_queries") as encode:
        result = match_capabilities(session, "python3、python")
    encode.assert_not_called()
    assert result["mode"] == "exact"
    assert result["items"] == [{"code": "skill:3", "name": "Python", "similarity": None}]


def test_capability_search_rejects_metadata_queries_but_keeps_descriptions():
    catalog = [{"code": "backend", "name": "后端开发", "phrases": ["后端开发"]}]
    with patch("app.core.semantic_search.capability_catalog", return_value=catalog), \
         patch("app.core.semantic_search.capability_aliases", return_value={}), \
         patch("app.core.semantic_search.encode_queries", return_value={"实现联系电话校验接口": "[1]"}), \
         patch("app.core.semantic_search._catalog_vectors", return_value={"后端开发": [1]}):
        assert match_capabilities(None, "候选人的联系电话？")["mode"] == "rejected"
        assert match_capabilities(None, "实现联系电话校验接口")["items"][0]["code"] == "backend"
