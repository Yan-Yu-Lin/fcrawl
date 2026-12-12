import pytest

from fcrawl.utils import location


@pytest.fixture(autouse=True)
def no_real_fixed_position(tmp_path_factory, monkeypatch):
    """Tests never read or write the developer's own ~/.fcrawl-location-fixed.json."""
    # Isolate the home gateway and credentials even when a test changes cwd.
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("isolated-home")))
    for name in ("FCRAWL_GATEWAY_TOKEN", "FIRECRAWL_API_URL", "FIRECRAWL_API_KEY", "FIRECRAWL_API_KEYS"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path_factory.mktemp("fixed-position") / location._FIXED
    monkeypatch.setattr(location, "_fixed_path", lambda: path)
    return path
