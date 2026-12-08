from types import SimpleNamespace
from unittest.mock import MagicMock

from redis.exceptions import RedisError

from app.core import cards


def test_workspace_score_cache_respects_changes_and_reuses_missing_scores(monkeypatch):
    saved = {}
    redis = MagicMock()
    redis.mget.side_effect = lambda keys: [saved.get(key) for key in keys]
    pipeline = redis.pipeline.return_value.__enter__.return_value
    pipeline.set.side_effect = lambda key, value, **_: saved.update({key: value})
    monkeypatch.setattr(cards, "get_redis", lambda: redis)
    monkeypatch.setattr(cards, "catalog_for", lambda _: {})
    monkeypatch.setattr(cards, "score_inputs", lambda *_, **__: [])

    def score_first(_session, _departments, job_id, *, workspace_ids, skill_catalog, scores_only):
        return {"candidates": {
            app_id: {"version_id": 6, "score": {"total": 60}, "match_skills": []} if app_id == 1
            else {"score": None} for app_id in workspace_ids
        }}

    retrieve = MagicMock(side_effect=score_first)
    monkeypatch.setattr(cards, "retrieval", retrieve)
    first = dict(id=1, job_id=2, version_id=6, job_revision="3", resume_revision="4")
    unscored = SimpleNamespace(**{**first, "id": 2})

    def fetch(rows, departments=(1,), policy=1, month=2026 * 12 + 11):
        return cards.workspace_matches(None, departments, rows, policy, {("skill.name", "filter")}, month)

    original = fetch([SimpleNamespace(**first), unscored])
    assert original[1]["score"]["total"] == 60
    assert fetch([unscored]) == {}
    assert fetch([SimpleNamespace(**first)]) == original
    assert retrieve.call_count == 1

    for changes in ({"job_revision": "7"}, {"resume_revision": "8"}, {"version_id": 9}, {"job_id": 10}):
        fetch([SimpleNamespace(**{**first, **changes})])
    fetch([SimpleNamespace(**first)], departments=(2,))
    fetch([SimpleNamespace(**first)], policy=2)
    fetch([SimpleNamespace(**first)], month=2026 * 12 + 12)
    assert retrieve.call_count == 8

    redis.mget.side_effect = RedisError()
    assert fetch([SimpleNamespace(**first)]) == original
    assert retrieve.call_count == 9


def test_workspace_score_cache_defers_missing_scores_without_changing_cached_scores(monkeypatch):
    cache = MagicMock()
    cache.mget.return_value = ['{"version_id":6,"score":{"total":60},"match_skills":[]}', None, 'null']
    monkeypatch.setattr(cards, "get_redis", lambda: cache)
    monkeypatch.setattr(cards, "catalog_for", lambda _: {})
    monkeypatch.setattr(cards, "score_inputs", lambda *_, **__: [])
    compute = MagicMock()
    monkeypatch.setattr(cards, "_compute_workspace_matches", compute)
    refresh = MagicMock()
    rows = [
        SimpleNamespace(id=app_id, job_id=2, version_id=6, job_revision="3", resume_revision="4")
        for app_id in (1, 2, 3)
    ]

    def fetch():
        return cards.workspace_matches(None, [1], rows, 1, set(), 2026 * 12 + 12, defer=refresh)

    assert fetch() == {1: {"version_id": 6, "score": {"total": 60}, "match_skills": []}}
    refresh.assert_called_once_with()
    compute.assert_not_called()

    cache.mget.return_value[1] = 'null'
    refresh.reset_mock()
    assert list(fetch()) == [1]
    refresh.assert_not_called()

    cache.mget.side_effect = RedisError()
    assert fetch() == {}
    refresh.assert_called_once_with()
    compute.assert_not_called()


def test_workspace_uses_current_stored_scores_when_cache_is_unavailable(monkeypatch):
    score = {"version_id": 6, "score": {"total": 27.7}, "match_skills": []}
    stored = MagicMock(return_value=[SimpleNamespace(id=1,payload=score),
                                    SimpleNamespace(id=2,payload={"score":None})])
    monkeypatch.setattr(cards, "score_inputs", stored)
    monkeypatch.setattr(cards, "catalog_for", lambda _: {})
    cache = MagicMock()
    cache.mget.side_effect = RedisError()
    monkeypatch.setattr(cards, "get_redis", lambda: cache)
    refresh = MagicMock()
    rows = [SimpleNamespace(id=app_id,job_id=2,version_id=6,job_revision="3",resume_revision="4")
            for app_id in (1,2,3)]
    assert cards.workspace_matches(None,[1],rows,1,set(),2026*12+12,defer=refresh) == {1:score}
    stored.assert_called_once_with(None,[1],application_ids=[1,2,3])
    assert len(cache.mget.call_args.args[0]) == 1
    refresh.assert_called_once_with()
