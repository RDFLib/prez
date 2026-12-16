from rdflib import Graph, URIRef
from rdflib.namespace import DCAT, RDF


def test_catalog_listing_anot(client):
    # As in conftest.link_for, neither catalog is guaranteed to be on the
    # default first page of this unordered listing. Fetch the whole fixture.
    r = client.get(
        "/catalogs",
        params={
            "_mediatype": "text/turtle",
            "_profile": "prez:OGCListingProfile",
            "limit": 1000,
        },
    )
    assert r.status_code == 200
    response_graph = Graph().parse(data=r.text, format="turtle")
    catalogs = set(response_graph.subjects(RDF.type, DCAT.Catalog))
    assert {
        URIRef("https://example.com/CatalogOne"),
        URIRef("https://example.com/CatalogTwo"),
    } <= catalogs


def test_catalog_anot(client, a_catprez_catalog_link):
    r = client.get(f"{a_catprez_catalog_link}?_mediatype=text/turtle")
    response_graph = Graph().parse(data=r.text)
    expected_response = (
        URIRef("https://example.com/CatalogOne"),
        RDF.type,
        DCAT.Catalog,
    )
    assert next(response_graph.triples(expected_response))


def test_catalog_no_mediatype(client, a_catprez_catalog_link):
    r = client.get(f"{a_catprez_catalog_link}", headers={"Accept": ""})
    assert r.status_code == 200


def test_lower_level_listing_anot(client, a_catprez_catalog_link):
    r = client.get(f"{a_catprez_catalog_link}/collections?_mediatype=text/turtle")
    response_graph = Graph().parse(data=r.text)
    expected_response = (
        URIRef("https://example.com/DCATResource"),
        RDF.type,
        DCAT.Resource,
    )
    assert next(response_graph.triples(expected_response))
