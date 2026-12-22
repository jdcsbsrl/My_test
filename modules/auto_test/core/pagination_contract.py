"""Pure row-count contract for sources with fixed-size, total-based pages."""


def expected_rows_on_page(total: int, page_number: int, page_size: int) -> int:
    """Return the expected rows on a 1-based page, including pages beyond the end.

    Callers must establish that their source uses a fixed-size page contract.
    This calculation alone cannot establish snapshot stability or row identity.
    """
    if (
        type(total) is not int
        or total < 0
        or type(page_number) is not int
        or page_number < 1
        or type(page_size) is not int
        or page_size < 1
    ):
        raise ValueError("Invalid fixed-page pagination inputs")
    return max(0, min(page_size, total - (page_number - 1) * page_size))
