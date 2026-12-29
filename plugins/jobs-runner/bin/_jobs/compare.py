"""Compare what the signed-in providers rent now: hardware, hourly price, stock and balance.

Nothing is rented.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from statistics import median
from typing import Any

from .drivers import DRIVERS
from .drivers.base import Driver
from .drivers.vast import RESULT_MAX_BYTES
from .files import MAX_LARGE_BYTES, MAX_UPLOAD_BYTES
from .model import JobsError, Offer
from .remote.supervisor import MAX_RESULT_BYTES


@dataclass(frozen=True)
class Needs:
    """What a task needs of its machine."""

    vram_gb: float = 0
    cpu_cores: float = 0
    ram_gb: float = 0
    #: Part of a card's name; empty takes any card.
    gpu: str = ""
    #: The files are private, or the job reads a secret stored at the provider: a secret only works on Modal.
    private_files: bool = False
    secret: bool = False
    #: The files or results are too large for a launch, so the machine must be reachable over SSH.
    large_files: bool = False


@dataclass
class Market:
    """What one provider answered."""

    provider: str
    prepaid: bool
    balance: float | None = None
    tops_up: bool | None = None
    offers: list[Offer] = field(default_factory=list)
    #: Why nothing of this provider can be used now; empty when something can.
    out: str = ""


#: Memory sizes in GB that cards are sold with. A provider may state what is usable, up to a tenth less.
_SOLD_GB = (6, 8, 10, 11, 12, 16, 20, 24, 32, 40, 48, 64, 80, 94, 96, 128, 141, 180, 192, 288)
_USABLE = 0.9
#: Words of a card's name that say who sells it or how it is built in, never which card it is.
_EXTRA = re.compile(
    r"nvidia|geforce|tesla|blackwell|edition|workstation|server|generation|max|q|pcie|sxm\d*|nvl|hbm\w*|ws|s|\d+gb"
)


def _plain_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def card(name: str) -> str:
    """Return the part of a provider's name that says which card it is, "" for a slice of one.

    Examples:
        >>> card("NVIDIA GeForce RTX 4090"), card("RTX_4090"), card("NVIDIA RTX PRO 6000 Blackwell Server Edition")
        ('rtx4090', 'rtx4090', 'rtxpro6000')
        >>> card("RTX_PRO_6000_WS"), card("A100-80GB"), card("A100_SXM4"), card("RTX PRO 6000 MIG 1g.24gb")
        ('rtxpro6000', 'a100', 'a100', '')
    """
    words = re.findall(r"[a-z0-9]+", name.lower())
    return "" if "mig" in words else "".join(word for word in words if not _EXTRA.fullmatch(word))


def _sold(stated: float | None) -> float | None:
    """Return the size a card is sold with, from what a provider states of its memory in GB.

    Examples:
        >>> _sold(23.99), _sold(22.5), _sold(24), _sold(31.8), _sold(1000), _sold(None)
        (24, 24, 24, 32, 1000, None)
    """
    if stated is None:
        return None
    return next((size for size in _SOLD_GB if size * _USABLE <= stated <= size), stated)


def fits(offer: Offer, needs: Needs) -> bool:
    """Say whether an offer has what is needed; a size the provider does not state never rules it out.

    Examples:
        >>> card = Offer("runpod", "NVIDIA RTX A4000", 0.2, vram_gb=16, stock="low")
        >>> fits(card, Needs(vram_gb=16, cpu_cores=8)), fits(card, Needs(vram_gb=24)), fits(card, Needs(gpu="a4000"))
        (True, False, True)
    """
    # Only a card is sold with more memory than it states.
    least = (needs.vram_gb, needs.cpu_cores, needs.ram_gb)
    return (
        offer.stock != "none"
        and all(
            has is None or has >= want
            for has, want in zip((_sold(offer.vram_gb), offer.cpu_cores, offer.ram_gb), least)
        )
        and _plain_name(needs.gpu) in _plain_name(offer.gpu)
    )


def ask(driver: Driver, needs: Needs) -> Market:
    """Read one provider; whatever stops that is said in the answer, so it never reads as having no offer."""
    market = Market(driver.name, driver.prepaid)
    if driver.prepaid and (needs.private_files or needs.secret):
        market.out = (
            "the job needs a provider secret, which only modal gets"
            if needs.secret
            else "private files go here only when the user agrees: leave out --private-files and quote with --allow-private"
        )
        return market
    if needs.large_files and not driver.takes_copies:
        market.out = f"it takes at most {MAX_UPLOAD_BYTES // 1024 // 1024} MiB of files"
        return market
    driver = replace(driver, direct=needs.large_files)
    try:
        if driver.prepaid:
            market.balance, market.tops_up = driver.balance(), driver.tops_up()
            if market.balance is None:
                market.out = "its balance cannot be read"
                return market
            if market.balance <= 0:
                market.out = "no credit is left"
                return market
        found = driver.compared(needs.vram_gb, needs.cpu_cores, needs.ram_gb)
        market.offers = [offer for offer in found if fits(offer, needs)]
        if not market.offers:
            market.out = "nothing it has now fits"
    except JobsError as error:
        market.out = f"it could not be read: {error}"
    return market


def ranked(markets: list[Market]) -> list[Offer]:
    """Order the usable offers: prepaid providers first, whose balance is a hard limit, then speed for the money.

    The marketplace scores its cards, and the same card elsewhere takes that score. One nobody scored comes after the
    scored ones of its kind, by its price.
    """
    prepaid = {market.provider: market.prepaid for market in markets}
    found = [offer for market in markets if not market.out for offer in market.offers]
    scores: dict[str, list[float]] = {}
    for offer in found:
        if offer.speed is not None and card(offer.gpu):
            scores.setdefault(card(offer.gpu), []).append(offer.speed)
    known = {name: median(values) for name, values in scores.items()}
    found = [replace(offer, speed=offer.speed or known.get(card(offer.gpu))) for offer in found]
    return sorted(
        found,
        key=lambda offer: (
            not prepaid[offer.provider],
            offer.price_hour / offer.speed if offer.speed else float("inf"),
            offer.price_hour,
            offer.provider,
            offer.gpu,
        ),
    )


def balance_line(market: Market) -> str:
    """Return the words that say what a provider's account holds.

    Examples:
        >>> balance_line(Market("vast", True, 4.5)), balance_line(Market("modal", False))
        ('4.50', 'postpaid')
    """
    if not market.prepaid:
        return "postpaid"
    return "unknown" if market.balance is None else f"{market.balance:.2f}"


def top_up_lines(market: Market) -> list[str]:
    """Say when a prepaid balance is no hard limit, or when nobody confirmed that it is one.

    Examples:
        >>> top_up_lines(Market("vast", True, 4.5, False)), top_up_lines(Market("modal", False))
        ([], [])
        >>> "does not say" in top_up_lines(Market("runpod", True, 4.5, None))[0]
        True
    """
    if not market.prepaid or market.balance is None or market.tops_up is False:
        return []
    if market.tops_up:
        return [f"WARN={market.provider} may charge you again when it runs low, so its balance is no hard limit"]
    return [f"WARN={market.provider} does not say whether it charges you again when it runs low; its console does"]


def _shown(offer: Offer) -> str:
    """Return one offer as a JSON line; what the provider does not state is left out."""
    sizes: dict[str, Any] = {"vram_gb": offer.vram_gb, "cpu_cores": offer.cpu_cores, "ram_gb": offer.ram_gb}
    sizes["speed_score"] = offer.speed
    row: dict[str, Any] = {"provider": offer.provider, "gpu": offer.gpu, "usd_per_hour": round(offer.price_hour, 3)}
    row.update({key: round(value, 1) for key, value in sizes.items() if value is not None})
    row.update({key: value for key, value in (("stock", offer.stock), ("tier", offer.tier)) if value})
    return json.dumps(row)


def lines(make_driver: Callable[[str], Driver], needs: Needs, limit: int) -> tuple[list[str], bool]:
    """Ask every provider at the same time and return what to print, and whether anything can be used."""
    names = sorted(DRIVERS)
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        markets = list(pool.map(lambda name: ask(make_driver(name), needs), names))
    said = [
        f"LIMITS=modal sends {MAX_UPLOAD_BYTES >> 20} MiB, runpod and vast {MAX_LARGE_BYTES >> 30} GiB; results "
        f"{MAX_RESULT_BYTES >> 20} MiB gzipped, vast {RESULT_MAX_BYTES >> 10} KiB; on runpod and vast larger results, or more "
        "than about 15 KB of packed files, go over SSH, up to 2 GiB: compare with --large-files, and quote larger results with "
        "--large-results"
    ]
    for market in markets:
        said.append(f"PROVIDER={market.provider} BALANCE_USD={balance_line(market)}")
        said += top_up_lines(market)
        if market.out:
            said.append(f"SKIPPED={market.provider} reason={market.out}")
    kept: list[Offer] = []
    for offer in ranked(markets):
        if sum(item.provider == offer.provider for item in kept) < limit:
            kept.append(offer)
    said += [f"{'BEST' if number == 0 else 'OFFER'}={_shown(offer)}" for number, offer in enumerate(kept)]
    return [*said, *([] if kept else ["BEST=none"])], bool(kept)
