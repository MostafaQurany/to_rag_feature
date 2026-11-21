from decimal import Decimal


def test_decimal_exact_addition():
    """Verify that decimal precision prevents binary floating-point drift."""
    float_val1 = 0.1
    float_val2 = 0.2
    # In binary floats, 0.1 + 0.2 != 0.3
    assert (float_val1 + float_val2) != 0.3

    # In exact Decimals, precision is preserved
    dec_val1 = Decimal("0.1")
    dec_val2 = Decimal("0.2")
    assert (dec_val1 + dec_val2) == Decimal("0.3")


def test_monetary_batch_summation():
    """Verify exact summation across thousands of small entries."""
    entry = Decimal("100.05")
    count = 10000
    total = sum(entry for _ in range(count))
    expected = Decimal("1000500.00")
    assert total == expected
