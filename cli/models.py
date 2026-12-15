# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
from enum import Enum


class AnalystType(str, Enum):
    MARKET = "market"
    # Wire value stays "social" for saved-config and string-keyed-caller
    # back-compat; the user-facing label is "Sentiment Analyst".
    SOCIAL = "social"
    NEWS = "news"
    FUNDAMENTALS = "fundamentals"
    # Enhanced deep-research analysts (opt-in)
    COMPLIANCE = "compliance"
    MODELER = "modeler"
    VALUATION = "valuation"
    COMPETITIVE = "competitive"
    CATALYST = "catalyst"


class AssetType(str, Enum):
    STOCK = "stock"
    CRYPTO = "crypto"
