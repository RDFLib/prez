from rdflib import Graph, URIRef
from rdflib.namespace import PROF, RDF

from prez.services.curie_functions import get_curie_id_for_uri


def test_profile(client_no_override):
    r = client_no_override.get("/profiles?limit=50")
    g = Graph().parse(data=r.text)
    assert (URIRef("https://prez.dev/profile/prez"), RDF.type, PROF.Profile) in g


def test_ogcprez_profile(client_no_override):
    r = client_no_override.get("/profiles/prez:OGCRecordsProfile")
    g = Graph().parse(data=r.text)
    assert (URIRef("https://prez.dev/OGCRecordsProfile"), RDF.type, PROF.Profile) in g


def test_profile_lists_are_whole(client_no_override):
    """Every list in a profile response is complete.

    Profiles use RDF lists, e.g. for sh:union paths. Each list node in a
    response must have both rdf:first and rdf:rest; a node with only rdf:rest
    means the list was split apart on its way out of the store.
    """
    listing = Graph().parse(data=client_no_override.get("/profiles?limit=100").text)
    profiles = set(listing.subjects(RDF.type, PROF.Profile))
    assert profiles

    list_nodes_seen = 0
    for profile in profiles:
        r = client_no_override.get(
            f"/profiles/{get_curie_id_for_uri(profile)}",
            headers={"Accept": "text/turtle"},
        )
        assert r.status_code == 200, profile

        g = Graph().parse(data=r.text, format="turtle")
        list_nodes = set(g.subjects(RDF.rest, None))
        list_nodes_seen += len(list_nodes)

        assert all((node, RDF.first, None) in g for node in list_nodes), profile

    # fails if no profile has a list, so the check above isn't vacuous
    assert list_nodes_seen
