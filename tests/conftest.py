import pytest

from fcrawl.utils import location


@pytest.fixture(autouse=True)
def no_real_fixed_position(tmp_path_factory, monkeypatch):
    """Tests never read or write the developer's own ~/.fcrawl-location-fixed.json."""
    path = tmp_path_factory.mktemp("fixed-position") / location._FIXED
    monkeypatch.setattr(location, "_fixed_path", lambda: path)
    return path
