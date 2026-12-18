"""Codex model names route to a fresh Codex home that carries the family cap."""

from __future__ import annotations

import pytest

import aggregator
from account_registry import DEFAULT_PROFILES


def _codex_entry(entry_id: str, caps: list[str], *, fresh: bool = True) -> dict:
    return {
        "id": entry_id,
        "provider": "codex",
        "config_dir": f"/tmp/{entry_id}",
        "active": True,
        "fresh": fresh,
        "caps": caps,
    }


@pytest.mark.parametrize(
    "model",
    [
        "astra",
        "gpt-6.3-astra",
        "gpt-6-astra",
        "sol",
        "gpt-6.2-sol",
        "gpt-5.6-sol",
        "gpt-6.1-terra",
        "gpt-6-luna",
        "GPT-6.3-Astra ",
    ],
)
def test_codex_model_ids_route_to_codex_home(model: str) -> None:
    snapshot = {"accounts": [_codex_entry("codex", ["terra", "sol", "luna", "astra"])]}

    decision = aggregator.choose_account(snapshot, model)

    assert decision["recommendation"]["id"] == "codex"


def test_codex_home_without_the_family_cap_is_not_chosen() -> None:
    snapshot = {"accounts": [_codex_entry("codex", ["terra", "sol", "luna"])]}

    decision = aggregator.choose_account(snapshot, "gpt-6.3-astra")

    assert decision["recommendation"] is None
    assert "no Codex home" in decision["reason"]


def test_stale_codex_home_is_not_chosen() -> None:
    snapshot = {"accounts": [_codex_entry("codex", ["astra"], fresh=False)]}

    assert aggregator.choose_account(snapshot, "astra")["recommendation"] is None


@pytest.mark.parametrize(
    "model", ["gpt-6.3-astra-codex", "gpt-astra", "nova", "6.2-sol"]
)
def test_non_codex_names_do_not_take_the_codex_branch(model: str) -> None:
    assert aggregator._codex_family(model) is None


def test_default_codex_profiles_carry_every_codex_family() -> None:
    codex = [p for p in DEFAULT_PROFILES if p.provider == "codex"]

    assert codex
    assert all(set(p.caps) == aggregator.CODEX_FAMILIES for p in codex)
