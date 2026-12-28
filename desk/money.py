"""Money is stored as whole minor units (kobo, cents). No floats anywhere."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# code: (symbol, decimal places)
CURRENCIES = {
    "NGN": ("₦", 2), "USD": ("$", 2), "GBP": ("£", 2), "EUR": ("€", 2), "GHS": ("GH₵", 2),
    "KES": ("KSh ", 2), "ZAR": ("R ", 2), "XOF": ("CFA ", 0), "XAF": ("FCFA ", 0), "UGX": ("USh ", 0),
    "TZS": ("TSh ", 2), "RWF": ("FRw ", 0), "EGP": ("E£", 2), "MAD": ("MAD ", 2), "CAD": ("CA$", 2),
    "AUD": ("A$", 2), "AED": ("AED ", 2), "INR": ("₹", 2), "CNY": ("CN¥", 2), "JPY": ("¥", 0),
}


def decimal(value, label):
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError(f"{label} must be a number.")
    if not number.is_finite():
        raise ValueError(f"{label} must be a number.")
    return number


def whole(number):
    return int(number.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def to_minor(value, currency, label):
    number = decimal(value, label)
    if abs(number) > Decimal("1e12"):
        raise ValueError(f"{label} is too large.")
    minor = number.scaleb(CURRENCIES[currency][1])
    if minor != minor.to_integral_value():
        raise ValueError(f"{label} has too many decimal places for {currency}.")
    return int(minor)


def plain(minor, currency):
    places = CURRENCIES[currency][1]
    return f"{Decimal(minor).scaleb(-places):.{places}f}"


def fmt(minor, currency):
    symbol, places = CURRENCIES[currency]
    value = f"{abs(Decimal(minor)).scaleb(-places):,.{places}f}"
    return f"{'-' if minor < 0 else ''}{symbol}{value}"
