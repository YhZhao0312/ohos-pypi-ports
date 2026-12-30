from importlib.machinery import EXTENSION_SUFFIXES
from itertools import product

import numpy as np

from abess import LinearRegression, pybind_cabess


def main():
    assert pybind_cabess.__file__.endswith(tuple(EXTENSION_SUFFIXES))
    # Orthogonal columns make the two relevant features unambiguous.
    x = np.array(list(product((-1, 1), repeat=5)), dtype=float)
    y = 1.5 + 3 * x[:, 1] - 2 * x[:, 4] + 0.01 * x[:, 0] * x[:, 2]
    model = LinearRegression(support_size=2, thread=1)
    model.fit(x, y)
    np.testing.assert_array_equal(np.flatnonzero(model.coef_), [1, 4])
    np.testing.assert_allclose(model.coef_, [0, 3, 0, 0, -2], atol=1e-6)
    np.testing.assert_allclose(model.intercept_, 1.5, atol=1e-6)
    unseen = np.array([[4, 2, 0, 1, -1], [0, -1, 3, 0, 2]], dtype=float)
    np.testing.assert_allclose(model.predict(unseen), [9.5, -5.5], atol=1e-6)


if __name__ == '__main__':
    main()
