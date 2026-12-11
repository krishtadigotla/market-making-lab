"""Exact fixed-point conversion between Coinbase decimal strings and integers."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PRODUCTS_PATH = Path(__file__).resolve().parents[2] / "config" / "products.toml"


class FixedPointError(ValueError):
    """MM-BOOK-002: a price or size has more decimals than the product allows."""


@dataclass(frozen=True)
class Scale:
    price_decimals: int
    size_decimals: int

    def price(self, s: str) -> int:
        return to_fixed(s, self.price_decimals)

    def size(self, s: str) -> int:
        return to_fixed(s, self.size_decimals)

    def price_str(self, v: int) -> str:
        return from_fixed(v, self.price_decimals)

    def size_str(self, v: int) -> str:
        return from_fixed(v, self.size_decimals)


def to_fixed(s: str, decimals: int) -> int:
    """'46471.13' with 2 decimals -> 4647113. Rejects extra precision, signs and junk."""
    whole, dot, frac = s.partition(".")
    if not whole.isdigit() or (dot and not frac.isdigit()):
        raise FixedPointError(f"MM-BOOK-002: not a non-negative decimal: {s!r}")
    frac = frac.rstrip("0")
    if len(frac) > decimals:
        raise FixedPointError(f"MM-BOOK-002: {s!r} has more than {decimals} decimals")
    return int(whole) * 10**decimals + int(frac.ljust(decimals, "0") or "0")


def from_fixed(v: int, decimals: int) -> str:
    """Inverse of to_fixed, with trailing zeros trimmed ('46471.1', '0.00061227', '3')."""
    if decimals == 0:
        return str(v)
    whole, frac = divmod(v, 10**decimals)
    frac_s = str(frac).rjust(decimals, "0").rstrip("0")
    return f"{whole}.{frac_s}" if frac_s else str(whole)


@lru_cache(maxsize=None)
def _table(path: str) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def scale_for(product: str, path: Path = PRODUCTS_PATH) -> Scale:
    entry = _table(str(path)).get(product)
    if entry is None:
        raise KeyError(f"MM-BOOK-003: no fixed-point scale for {product!r} in {path}; add it there")
    return Scale(entry["price_decimals"], entry["size_decimals"])
