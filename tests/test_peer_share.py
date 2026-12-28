"""同行 10-K 进提示词的部分：业务、竞争、管理层讨论都要有。"""
from ir_agent.sources import peer_filings as P
from ir_agent.sources.annual_sections import Section


def _s(key, n):
    return Section(key, key, key, 0, key[0] * n)


def test_每一节都进得了提示词():
    text = "\n\n".join(P._parts([_s("business", 6000), _s("core_competency", 500), _s("outlook", 6000)]))
    seen = text[:P.PROMPT_LIMIT]
    assert "c" * 500 in seen                         # 短的一节完整
    assert seen.count("b") > 2500 and seen.count("o") > 2500
    assert text.count("b") >= 6000 and text.count("o") >= 6000       # 其余部分仍在库里，可供核对


def test_都放得下就不拆():
    assert P._parts([_s("business", 100), _s("outlook", 100)]) == [f"【business】\n{'b' * 100}", f"【outlook】\n{'o' * 100}"]
