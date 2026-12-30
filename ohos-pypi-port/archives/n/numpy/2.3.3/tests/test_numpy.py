"""Smoke-test the installed NumPy extensions and linear algebra backend."""
from importlib.machinery import EXTENSION_SUFFIXES

import numpy as np
from numpy._core import _multiarray_umath
from numpy.linalg import _umath_linalg


def main():
    assert np.__version__ == '2.3.3', np.__version__
    for native in (_multiarray_umath, _umath_linalg):
        assert native.__file__.endswith(tuple(EXTENSION_SUFFIXES)), native.__file__

    values = np.arange(6).reshape(2, 3)
    np.testing.assert_array_equal(values + [1, 2, 3], [[1, 3, 5], [4, 6, 8]])
    matrix = np.array([[3.0, 1.0], [1.0, 2.0]])
    rhs = np.array([9.0, 8.0])
    solution = np.linalg.solve(matrix, rhs)
    np.testing.assert_allclose(solution, [2.0, 3.0])
    np.testing.assert_allclose(matrix @ solution, rhs)


if __name__ == '__main__':
    main()
