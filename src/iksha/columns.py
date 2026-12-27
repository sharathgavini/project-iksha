"""Compare one row of numbers with very many others, exactly and without extra packages.

Each column of a block is kept as one large whole number with 16 bits per row. Multiplying it by one number
multiplies all rows at once, which is about four times faster in Python than going from row to row.
"""

from __future__ import annotations

import sys
from array import array

START, HALF = 1 << 40, 1 << 15  # Every sum gets 64 bits and starts high enough to stay positive.


class Block:
    def __init__(self, data: bytes, dimensions: int):
        """Rows one after another, as signed 16-bit numbers with the low byte first."""
        self.rows, left = divmod(len(data), 2 * dimensions)
        if left or not self.rows:
            raise ValueError("the data is not a whole number of rows")
        numbers = array("H", data)  # Only moved around here, so the byte order of the computer does not matter.
        # Turning the highest bit around adds HALF to every number, so that none is negative.
        turn = int.from_bytes(HALF.to_bytes(2, "little") * self.rows, "little")
        self.columns = [int.from_bytes(numbers[j::dimensions].tobytes(), "little") ^ turn for j in range(dimensions)]

    def scores(self, needle: list[int]) -> array:
        """The sum of products with each row. The needle has whole numbers of 16 bits too."""
        lanes = -(-self.rows // 4)
        keep = int.from_bytes((HALF * 2 - 1).to_bytes(8, "little") * lanes, "little")
        a = b = c = d = int.from_bytes(START.to_bytes(8, "little") * lanes, "little")
        for column, number in zip(self.columns, needle, strict=True):
            if number:  # Every fourth row together, so that there is room for the sums.
                a += (column & keep) * number
                b += (column >> 16 & keep) * number
                c += (column >> 32 & keep) * number
                d += (column >> 48 & keep) * number
        out = array("q", bytes(4 * lanes * 8))
        for first, sums in enumerate((a, b, c, d)):
            part = array("q", sums.to_bytes(lanes * 8, "little"))
            if sys.byteorder == "big":
                part.byteswap()
            out[first::4] = part
        extra = START + HALF * sum(needle)
        return array("q", [value - extra for value in out[:self.rows]])
