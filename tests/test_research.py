import json

import pytest

from reel_radar.providers import ProviderError
from reel_radar.research import ClaimCheck, RepoReview, Verdict, build_prompt, overall_label, review_repos

GH = {"Flash-MoE": {"found": True, "name": "Flash-MoE", "full_name": "a/flash-moe", "stars": 900},
      "Ghost": {"found": False}}


class P:
    def __init__(self, name, text=None, exc=None):
        self.name, self.text, self.exc, self.prompts = name, text, exc, []

    def complete(self, prompt):
        self.prompts.append(prompt)
        if self.exc:
            raise self.exc
        return self.text


def _rev(*vs):
    return RepoReview(name="x", claims=[ClaimCheck(claim="c", verdict=v, evidence="e") for v in vs])


def test_overall_label_rules():
    C, U, X = Verdict.confirmed, Verdict.unverifiable, Verdict.contradicted
    assert overall_label(_rev()) == "Kontrol edilmedi"
    assert overall_label(_rev(U, U)) == "Kontrol edilmedi"
    assert overall_label(_rev(C, C)) == "Doğrulandı"
    assert overall_label(_rev(C, U)) == "Doğrulandı"   # unverifiable side claims don't count
    assert overall_label(_rev(C, X)) == "Kısmen"
    assert overall_label(_rev(X, U)) == "Çelişiyor"


def test_loose_verdicts():
    assert ClaimCheck(claim="c", verdict="Doğrulandı", evidence="e").verdict is Verdict.confirmed
    assert ClaimCheck(claim="c", verdict="weird", evidence="e").verdict is Verdict.unverifiable


def test_review_uses_only_found_repos_and_falls_back():
    reply = json.dumps({"repos": [{"name": "flash-moe", "claims": [
        {"claim": "900 yıldız", "verdict": "dogrulandi", "evidence": "stars=900"}],
        "usefulness": "Dene."}]})
    bad, good = P("a", exc=ProviderError("503")), P("b", reply)
    out, used = review_repos(["900 yıldız"], GH, "profil", chain=[bad, good], readme=lambda n: "README text")
    assert used == "b" and out["Flash-MoE"]["label"] == "Doğrulandı" and out["Flash-MoE"]["usefulness"] == "Dene."
    assert "Ghost" not in good.prompts[0] and "README text" in good.prompts[0] and '"stars": 900' in good.prompts[0]


def test_no_found_repo_means_no_request():
    p = P("a", "{}")
    assert review_repos(["c"], {"G": {"found": False}}, chain=[p]) == ({}, None) and p.prompts == []


def test_all_fail_raises():
    with pytest.raises(ProviderError):
        review_repos([], GH, chain=[P("a", "not json")], readme=lambda n: "")


def test_prompt_has_no_placeholders():
    assert "<<" not in build_prompt([], [{"name": "n", "full_name": "a/n"}], "")


def test_match_name_variants():
    from reel_radar.research import match_name
    gh = {"Open Generative AI": {"full_name": "Anil-matcha/Open-Generative-AI"}}
    assert match_name("Anil-matcha/Open-Generative-AI", gh) == "Open Generative AI"
    assert match_name("open-generative-ai", gh) == "Open Generative AI"
    assert match_name("Other", gh) == "Other"


def test_prompt_mentions_growth_rule():
    assert "grow after a reel is posted" in build_prompt([], [], "")
