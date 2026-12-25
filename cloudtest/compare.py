import sys, numpy as np
a, b = np.load(sys.argv[1]), np.load(sys.argv[2])
assert a.files == b.files
for k in a.files:
    assert a[k].shape == b[k].shape, (k, a[k].shape, b[k].shape)
    print(k, a[k].shape, "max difference", float(np.abs(a[k] - b[k]).max()), "peak", float(np.abs(a[k]).max()))
    assert np.allclose(a[k], b[k], atol=1e-5)
print("SAME OUTPUT")
