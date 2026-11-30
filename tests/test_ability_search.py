from app.core.ability_search import bm25_scores, fuse_ability_ranks


def test_bm25_keeps_technical_terms_and_searches_chinese_phrases():
    documents = {1: "javascript 前端页面开发", 2: "java 容器化部署", 3: "容器化发布和服务部署"}
    assert set(bm25_scores(documents, "java")) == {2}
    assert set(bm25_scores(documents, "容器化发布")) == {2, 3}
    assert fuse_ability_ranks(bm25_scores(documents, "容器化发布"))[0] == 3


def test_rank_fusion_preserves_candidates_from_either_lane_and_rewards_agreement():
    assert fuse_ability_ranks({1: 2, 2: 1}, {3: .8, 2: .7}) == [2, 1, 3]
