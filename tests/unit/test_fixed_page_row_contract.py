"""Fixed-page arithmetic used by independently scoped domain callers."""

import pytest

from modules.auto_test.core.pagination_contract import expected_rows_on_page
from modules.auto_test.core.export_requirement_1003531 import expected_page_rows


@pytest.mark.parametrize("total,size", [(0, 2), (1, 2), (2, 2), (3, 2), (4, 2), (7, 3)])
def test_counts_match_real_slices_and_legacy_export(total, size):
    values = list(range(total))
    counts = []
    for number in range(1, (total + size - 1) // size + 3):
        expected = len(values[(number - 1) * size : number * size])
        assert expected_rows_on_page(total, number, size) == expected
        if expected:
            counts.append(expected)
    assert counts == expected_page_rows(total, size)


@pytest.mark.parametrize(
    "args", [(-1, 1, 2), (True, 1, 2), (1.0, 1, 2), (1, 0, 2), (1, True, 2), (1, 1, 0), (1, 1, False), (1, 1, 2.0)]
)
def test_invalid_fixed_page_inputs_are_rejected(args):
    with pytest.raises(ValueError, match="pagination inputs"):
        expected_rows_on_page(*args)


def test_large_total_does_not_materialize_pages():
    assert expected_rows_on_page(10**30 + 1, 10**30 // 2 + 1, 2) == 1
