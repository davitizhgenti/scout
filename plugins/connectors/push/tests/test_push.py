from scout.core import registry
from scout.testing import make_item


def feed():
    cls = registry.get("source", "ingest")      # the old name still resolves (alias of push)
    return cls(cls.Params())


def test_maps_a_pushed_record_to_an_item():
    f = feed()
    item = f.to_item(f.validate({"url": "https://www.imc.com/prosperity?utm_source=x", "title": "IMC Prosperity 4",
                                 "source": "watch:imc", "deadline": "2099-02-01", "tags": ["quant"]}))
    assert item.url == "https://www.imc.com/prosperity" and item.source == "watch:imc"
    assert item.deadline == "2099-02-01" and item.tags == ["quant"]    # normalize parses the date later


def test_defaults_to_the_ingest_source_label():
    f = feed()
    assert f.to_item(f.validate({"url": "https://x.org/a", "title": "A"})).source == "ingest"


def test_nothing_to_pull(ctx):
    assert list(feed().records(ctx)) == []
