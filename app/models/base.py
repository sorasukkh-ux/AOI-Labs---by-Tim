"""Shared pieces for the models."""
from decimal import Decimal, ROUND_HALF_UP

from ..db import col, get_db, DuplicateKey, AFTER      # noqa: F401  (re-exported for the models)
from ..timeutil import now_utc

NO_ID = {"_id": 0}          # projection: MongoDB's internal _id never leaves the model layer


class ValidationError(Exception):
    """A business rule was broken. `key` is a translation key; `params` fill its {placeholders}."""

    def __init__(self, key, **params):
        super().__init__(key)
        self.key, self.params = key, params


def audit_new(ope_user):
    now = now_utc()
    return {"OPE_USER": ope_user, "REGIST_DATE": now, "LAST_UPDATE": now}


def audit_update(ope_user):
    return {"OPE_USER": ope_user, "LAST_UPDATE": now_utc()}


def round_half_up(value, places=2):
    """Rounds the way people do on paper (0.005 -> 0.01), not banker's rounding."""
    quantum = Decimal(1).scaleb(-places)
    return float(Decimal(str(value or 0)).quantize(quantum, rounding=ROUND_HALF_UP))


CALC_CHARS = set("0123456789.+-*/() ")
CALC_MAX = 120


def calc(text):
    """Update 156: the value of a simple sum typed in a number field - numbers, + - * / and brackets
    (x, X, × and ÷ also work). Raises ValueError for anything else. No eval: a small recursive-descent parser."""
    expr = str(text).replace("×", "*").replace("x", "*").replace("X", "*").replace("÷", "/")
    if not expr.strip() or len(expr) > CALC_MAX or not set(expr) <= CALC_CHARS:
        raise ValueError("not a number or sum")
    tokens, i = [], 0
    while i < len(expr):
        c = expr[i]
        if c == " ":
            i += 1
        elif c.isdigit() or c == ".":
            j = i
            while j < len(expr) and (expr[j].isdigit() or expr[j] == "."):
                j += 1
            tokens.append(float(expr[i:j]))         # "1.2.3" raises ValueError
            i = j
        else:
            tokens.append(c)
            i += 1
    pos = [0]

    def peek():
        return tokens[pos[0]] if pos[0] < len(tokens) else None

    def take():
        pos[0] += 1
        return tokens[pos[0] - 1]

    def factor():
        t = peek()
        if t in ("+", "-"):
            take()
            return factor() if t == "+" else -factor()
        if t == "(":
            take()
            v = expr_()
            if take() != ")":
                raise ValueError("bracket")
            return v
        if isinstance(t, float):
            return take()
        raise ValueError("number expected")

    def term():
        v = factor()
        while peek() in ("*", "/"):
            if take() == "*":
                v *= factor()
            else:
                d = factor()
                if d == 0:
                    raise ValueError("division by zero")
                v /= d
        return v

    def expr_():
        v = term()
        while peek() in ("+", "-"):
            v = v + term() if take() == "+" else v - term()
        return v

    try:
        value = expr_()
    except IndexError:
        raise ValueError("incomplete")
    if pos[0] != len(tokens):
        raise ValueError("unexpected")
    return value


def to_number(text, default=None):
    """Parses a form value. Returns `default` when blank, raises ValueError when not a number."""
    if text is None:
        return default
    if isinstance(text, (int, float)):
        value = float(text)
    else:
        text = str(text).strip().replace(",", "")
        if text == "":
            return default
        try:
            value = float(text)
        except ValueError:
            value = calc(text)                    # update 156: "(28 * 2) + 5" typed in a weight field
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("not a finite number")
    return value


def clean_text(text, max_len=200):
    return " ".join(str(text or "").split())[:max_len]
