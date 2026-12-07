"""Local cache."""
import pickle


def load_cached(blob: bytes):
    """Restore a cached object."""
    return pickle.loads(blob)
