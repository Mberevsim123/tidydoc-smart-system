from __future__ import annotations

from ..checks.records import NotNegative, SameWord, SharedValue
from ..kinds import Kind
from ..schema import hint
from .base import DataProfile, Role

QUANTITY = hint(
    "qty", "quantity", "quantities", "stock", "in stock", "stock level", "reorder level", "units sold"
)
PRICE = hint("price", "cost", "selling price", "unit price", "unit cost", "cost price")
_UNITS = {
    spelling: unit
    for unit, spellings in {
        "piece": ("pc", "pcs", "piece", "pieces"),
        "kilogram": ("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"),
        "gram": ("g", "gram", "grams"),
        "litre": ("l", "ltr", "ltrs", "litre", "litres", "liter", "liters"),
        "millilitre": ("ml", "mls", "millilitre", "millilitres"),
        "carton": ("ctn", "ctns", "carton", "cartons"),
        "dozen": ("doz", "dozen", "dozens"),
    }.items()
    for spelling in spellings
}


class StockProfile(DataProfile):
    key = "products"
    title = "Products and stock"
    roles = (
        Role(hint("products?", "items?", "sku", "barcode"), speaks=2),
        Role(PRICE, speaks=1, kind=Kind.MONEY),
        Role(QUANTITY, speaks=2),
        Role(hint("units?", "uom", "unit of measure"), speaks=1),
        Role(hint("expiry(?: date)?"), optional=True),
    )
    extra_checks = (
        SameWord(hint("units?", "uom", "unit of measure"), "Unit written in the same way", _UNITS),
        NotNegative(QUANTITY), NotNegative(PRICE),
        SharedValue(hint("sku", "barcode", "(?:product|item|stock) ?(?:id|code|no|number)"),
                    "The same code on several rows"),
    )  # fmt: skip
