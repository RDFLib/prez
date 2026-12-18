"""How query results become a graph, and what that means for blank nodes.

The repositories move CONSTRUCT results through N-Triples, which is what keeps the
per-triple work out of Python. A consequence worth stating in a test: blank node
labels are scoped to the document they arrive in, so a blank node in one query's
results is a different node from one in another query's results. Prez's rdflib path
has always behaved this way, and so has every deployment against a remote endpoint,
which loads the endpoint's N-Triples response.
"""

import random
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from pyoxigraph import BlankNode, NamedNode, RdfFormat, Store

from prez.config import settings
from prez.repositories import PyoxigraphRepo
from prez.repositories.remote_sparql import RemoteSparqlRepo

GEOMETRY = "http://www.opengis.net/ont/geosparql#hasGeometry"
WKT = "http://www.opengis.net/ont/geosparql#asWKT"


@pytest.fixture
def repo() -> PyoxigraphRepo:
    store = Store()
    store.load(
        (
            f"<http://feature> <{GEOMETRY}> _:g .\n" f'_:g <{WKT}> "POINT(0 0)" .\n'
        ).encode(),
        RdfFormat.N_TRIPLES,
    )
    return PyoxigraphRepo(store)


@pytest.mark.asyncio
async def test_blank_node_structure_survives_within_one_query(repo):
    """The path through a blank node is intact when one query returns all of it."""
    store = await repo.rdf_query_to_oxigraph_store(
        f"""CONSTRUCT {{ ?f <{GEOMETRY}> ?g . ?g <{WKT}> ?wkt }}
            WHERE {{ ?f <{GEOMETRY}> ?g . ?g <{WKT}> ?wkt }}"""
    )
    geometries = list(
        store.quads_for_pattern(NamedNode("http://feature"), NamedNode(GEOMETRY), None)
    )
    assert len(geometries) == 1
    geometry = geometries[0].object
    assert isinstance(geometry, BlankNode)
    # the same blank node carries the geometry literal
    assert len(list(store.quads_for_pattern(geometry, NamedNode(WKT), None))) == 1


@pytest.mark.asyncio
async def test_blank_nodes_from_separate_queries_are_separate_nodes(repo):
    """Two queries into one store: each brings its own blank nodes.

    Documented rather than desirable - it is what a blank node label means, and what
    the rdflib and remote endpoint paths have always done. Prez asks for the whole
    path through a blank node in a single query for this reason.
    """
    store = Store()
    for predicate in (GEOMETRY, WKT):
        await repo.rdf_query_to_oxigraph_store(
            f"CONSTRUCT {{ ?s <{predicate}> ?o }} WHERE {{ ?s <{predicate}> ?o }}",
            into_store=store,
        )
    blank_nodes = {
        term
        for quad in store
        for term in (quad.subject, quad.object)
        if isinstance(term, BlankNode)
    }
    assert len(blank_nodes) == 2


@pytest.mark.asyncio
async def test_empty_results_leave_the_store_alone(repo):
    store = await repo.rdf_query_to_oxigraph_store(
        "CONSTRUCT { ?s <http://nothing> ?o } WHERE { ?s <http://nothing> ?o }"
    )
    assert len(store) == 0


def _features_with_geometries(count: int) -> str:
    """N-Triples for ``count`` features, each with a blank node geometry."""
    return "".join(
        f"<http://feature/{i}> <{GEOMETRY}> _:g{i} .\n"
        f'_:g{i} <{WKT}> "POINT({i} 0)" .\n'
        for i in range(count)
    )


def _assert_each_geometry_is_one_node(store: Store, count: int):
    """Each feature's geometry is one blank node, and it is the node with the WKT."""
    geometries = {
        quad.object for quad in store.quads_for_pattern(None, NamedNode(GEOMETRY), None)
    }
    with_wkt = {
        quad.subject for quad in store.quads_for_pattern(None, NamedNode(WKT), None)
    }
    assert len(geometries) == count
    assert geometries == with_wkt


@pytest.mark.asyncio
async def test_blank_nodes_survive_a_large_result():
    """Blank nodes keep their identity in a large query result.

    The UNION returns every triple twice, so the result is large and the triples
    about one blank node are far apart in it.
    """
    count = 2000
    store = Store()
    store.load(_features_with_geometries(count).encode(), RdfFormat.N_TRIPLES)
    pattern = f"?f <{GEOMETRY}> ?g . ?g <{WKT}> ?wkt"
    result = await PyoxigraphRepo(store).rdf_query_to_oxigraph_store(
        f"CONSTRUCT {{ {pattern} }} WHERE {{ {{ {pattern} }} UNION {{ {pattern} }} }}"
    )
    _assert_each_geometry_is_one_node(result, count)


@pytest.mark.asyncio
async def test_blank_nodes_survive_a_large_remote_response():
    """Blank nodes keep their identity in a large remote endpoint response.

    The response's triples are shuffled, as an endpoint returns them in no set
    order, so the triples about one blank node are far apart in it.
    """
    count = 2000
    lines = _features_with_geometries(count).splitlines(keepends=True)
    random.Random(0).shuffle(lines)
    response = httpx.Response(
        200,
        content="".join(lines).encode(),
        headers={"content-type": "application/n-triples"},
    )
    with patch.object(settings, "sparql_endpoint", "http://test-sparql-endpoint.com"):
        remote_repo = RemoteSparqlRepo(Mock(spec=httpx.AsyncClient))
    with patch.object(remote_repo, "_send_query", AsyncMock(return_value=response)):
        result = await remote_repo.rdf_query_to_oxigraph_store("CONSTRUCT {} WHERE {}")
    _assert_each_geometry_is_one_node(result, count)
