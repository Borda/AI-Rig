"""The comparison names what can be rented now, prepaid providers first, and says why a provider is left out."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from _jobs import compare
from _jobs.drivers import make, vast
from _jobs.model import JobsError

_RATES = {"cpu_hour_cost": "0.05", "mem_gib_hour_cost": "0.01", "gpu_hour_cost_l4": "0.5", "gpu_hour_cost_t4": "0.2"}
_CARDS = [
    {"gpuId": "Card 24", "communityCloud": True, "communityPricePerHr": 0.9, "available": True, "memoryInGb": 24},
    {"gpuId": "Card 48", "communityCloud": True, "communityPricePerHr": 2.0, "available": True, "memoryInGb": 48},
    {"gpuId": "RTX 4090", "communityCloud": True, "communityPricePerHr": 0.8, "available": True, "memoryInGb": 24},
    {"gpuId": "Sold out", "communityCloud": True, "communityPricePerHr": 0.1, "available": False, "memoryInGb": 24},
]
_MACHINES = [
    {"gpu_name": "RTX 4090", "dph_total": 1.2, "gpu_ram": 24576, "cpu_ram": 65536, "cpu_cores_effective": 16},
    {"gpu_name": "RTX 4090", "dph_total": 1.1, "gpu_ram": 24576, "cpu_ram": 32768, "cpu_cores_effective": 8},
    {"gpu_name": "Tesla P40", "dph_total": 0.1, "gpu_ram": 24576, "cpu_ram": 32768, "cpu_cores_effective": 8},
]
_SPEEDS = {"RTX 4090": 80, "Tesla P40": 4}
_MACHINES = [{**row, "dlperf": _SPEEDS[row["gpu_name"]]} for row in _MACHINES]


class _Providers:
    """Scripted clients of all three providers."""

    def __init__(self) -> None:
        self.credit = {"runpod": 5.0, "vast": 5.0}
        self.down = ""

    def __call__(self, argv, timeout, env):
        """Answer one client call."""
        words = list(argv)
        name = next(item for item in ("runpodctl", "vastai", "modal") if item in words)
        if name.startswith(self.down or "-"):
            raise JobsError(f"{name} did not answer", "CAUSE=transport")
        if name == "modal":
            return 0, json.dumps(_RATES), ""
        if "user" in words:
            return 0, json.dumps({"id": 1, "clientBalance": self.credit["runpod"], "credit": self.credit["vast"]}), ""
        return 0, json.dumps(_CARDS if name == "runpodctl" else _MACHINES), ""


@pytest.fixture
def providers() -> _Providers:
    """Give all three providers with credit and offers."""
    return _Providers()


@pytest.fixture
def compared(providers: _Providers) -> Callable[..., tuple[list[str], list[dict]]]:
    """Compare for some needs and return the lines and the offers in their order."""

    def run(**needs: object) -> tuple[list[str], list[dict]]:
        lines, _ = compare.lines(lambda name: make(name, providers), compare.Needs(**needs), 3)
        rows = [line.partition("=")[2] for line in lines if line.startswith(("BEST=", "OFFER="))]
        return lines, [json.loads(row) for row in rows if row != "none"]

    return run


def test_prepaid_offer_leads_cheaper_postpaid_one(compared: Callable) -> None:
    """A hard limit counts for more than a lower price; then speed for the money, with unscored cards last."""
    lines, offers = compared(vram_gb=20)

    assert [(offer["provider"], offer["gpu"]) for offer in offers] == [
        ("runpod", "RTX 4090"),
        ("vast", "RTX_4090"),
        ("vast", "Tesla_P40"),
        ("runpod", "Card 24"),
        ("runpod", "Card 48"),
        ("modal", "L4"),
    ]
    assert (offers[0]["speed_score"], offers[1]["usd_per_hour"]) == (80, 1.1)
    assert "PROVIDER=runpod BALANCE_USD=5.00" in lines
    assert "PROVIDER=modal BALANCE_USD=postpaid" in lines


@pytest.mark.parametrize(
    ("need", "reason"),
    [
        pytest.param("private_files", "--allow-private", id="private-files"),
        pytest.param("secret", "only modal", id="secret"),
    ],
)
def test_private_need_leaves_modal_and_says_why(compared: Callable, need: str, reason: str) -> None:
    """Modal alone is offered, and what the user could do about it stands beside the others."""
    lines, offers = compared(vram_gb=20, **{need: True})

    assert {offer["provider"] for offer in offers} == {"modal"}
    assert sum(line.startswith("SKIPPED=") and reason in line for line in lines) == 2


def test_provider_without_credit_is_left_out(providers: _Providers, compared: Callable) -> None:
    """An offer nobody could pay for is no offer."""
    providers.credit["runpod"] = 0

    lines, offers = compared(vram_gb=20)

    assert offers[0]["provider"] == "vast"
    assert "SKIPPED=runpod reason=no credit is left" in lines


def test_silent_provider_is_named_beside_others(providers: _Providers, compared: Callable) -> None:
    """A client that does not answer hides neither the other providers nor that it was not read."""
    providers.down = "modal"

    lines, offers = compared(vram_gb=20)

    assert {offer["provider"] for offer in offers} == {"runpod", "vast"}
    assert any(line.startswith("SKIPPED=modal reason=it could not be read") for line in lines)


def _paged(offers: int, asked: list[str]) -> Callable:
    """Return a marketplace client that never gives more than its page, like the real one."""

    def run(argv, timeout, env):
        query = argv[argv.index("offers") + 1]
        asked.append(query)
        least = float(query.rpartition("dph_total>=")[2])
        prices = [price for price in (0.01 * number for number in range(1, offers + 1)) if price >= least]
        rows = [{"gpu_name": f"C{round(price * 100)}", "dph_total": price, "gpu_ram": 24576} for price in prices]
        return 0, json.dumps(rows[: vast.PAGE]), ""

    return run


def test_marketplace_is_read_past_first_reply() -> None:
    """A card dearer than the first page of offers is compared too."""
    asked: list[str] = []

    found = make("vast", _paged(vast.PAGE + 40, asked)).compared(0, 0, 0)

    assert len(found) == vast.PAGE + 40
    assert len(asked) == 2


def test_marketplace_without_end_is_no_whole_list() -> None:
    """Reading that has to stop says so instead of comparing a part of the offers."""
    same = [{"gpu_name": "C", "dph_total": 0.5, "gpu_ram": 24576}] * vast.PAGE

    with pytest.raises(JobsError, match="more offers"):
        make("vast", lambda argv, timeout, env: (0, json.dumps(same), "")).compared(0, 0, 0)


def test_need_nobody_meets_gives_no_best(compared: Callable) -> None:
    """Nothing is recommended below what the task needs."""
    lines, offers = compared(vram_gb=500)

    assert offers == []
    assert lines[-1] == "BEST=none"


def test_sizes_that_decide_are_said(compared: Callable) -> None:
    """The agent reads the limits from the program, which has them from the code that applies them."""
    lines, _ = compared()

    said = next(line for line in lines if line.startswith("LIMITS="))
    for part in ("modal sends 20 MiB", "runpod and vast 2 GiB", "results 1 MiB gzipped, vast 384 KiB", "--large-files"):
        assert part in said


@pytest.mark.parametrize(
    ("stated", "asked", "enough"),
    [(24.0, 26, False), (23.99, 24, True), (22.5, 24, True), (23.99, 26, False), (31.8, 32, True), (None, 80, True)],
)
def test_card_is_judged_by_the_size_it_is_sold_with(stated: float | None, asked: float, enough: bool) -> None:
    """A provider may state a little less than the card is sold with, which makes no smaller card fit."""
    offer = compare.Offer("vast", "RTX_4090", 0.4, vram_gb=stated, stock="offered")

    assert compare.fits(offer, compare.Needs(vram_gb=asked)) is enough


def test_machine_memory_is_counted_as_query_counts_it() -> None:
    """A host with 64,300 MB passes a query for 64 GB, so the comparison must not drop it."""
    row = {"gpu_name": "RTX 4090", "dph_total": 1.2, "gpu_ram": 24564, "cpu_ram": 64300, "cpu_cores_effective": 16}
    driver = make("vast", lambda *_args: (0, json.dumps([row]), ""))

    (offer,) = driver.compared(24, 0, 64)

    assert compare.fits(offer, compare.Needs(vram_gb=24, ram_gb=64))
    assert not compare.fits(
        compare.Offer("vast", "H100_NVL", 2.0, vram_gb=94, stock="offered"), compare.Needs(vram_gb=96)
    )
