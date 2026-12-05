from pyshacl import validate
from rdflib import Graph
from rdflib import RDF, URIRef

SHAPES_TTL = """
@prefix sh:   <http://www.w3.org/ns/shacl#> .
@prefix fmea: <http://example.org/fmea#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

fmea:FMEAEntryShape a sh:NodeShape ;
    sh:targetClass fmea:FMEAEntry ;
    sh:property [ sh:path fmea:forCase ; sh:minCount 1 ; sh:maxCount 1 ] ;
    sh:property [ sh:path fmea:hasFailureMode ; sh:minCount 1 ] ;
    sh:property [ sh:path fmea:hasCause ; sh:minCount 1 ] ;
    sh:property [ sh:path fmea:hasEffect ; sh:minCount 1 ] ;
    sh:property [ sh:path prov:wasDerivedFrom ; sh:minCount 1 ] ;
    sh:property [ sh:path fmea:severity ; sh:datatype xsd:integer ;
        sh:minCount 1 ; sh:maxCount 1 ; sh:minInclusive 1 ; sh:maxInclusive 10 ] ;
    sh:property [ sh:path fmea:occurrence ; sh:datatype xsd:integer ;
        sh:minCount 1 ; sh:maxCount 1 ; sh:minInclusive 1 ; sh:maxInclusive 10 ] ;
    sh:property [ sh:path fmea:detection ; sh:datatype xsd:integer ;
        sh:minCount 1 ; sh:maxCount 1 ; sh:minInclusive 1 ; sh:maxInclusive 10 ] ;
    sh:property [ sh:path fmea:hasPreventionControl ; sh:minCount 1 ;
        sh:severity sh:Warning ; sh:message "Missing a PreventionControl." ] ;
    sh:property [ sh:path fmea:hasDetectionControl ; sh:minCount 1 ;
        sh:severity sh:Warning ; sh:message "Missing a DetectionControl." ] .
"""

with open("shapes.ttl", "w", encoding="utf-8") as f:
    f.write(SHAPES_TTL.strip())

data_graph = Graph().parse("fmea_data.ttl", format="turtle")
ont_graph = Graph().parse("fmea_schema.ttl", format="turtle")
shacl_graph = Graph().parse("shapes.ttl", format="turtle")


n = len(list(data_graph.subjects(RDF.type, URIRef("http://example.org/fmea#FMEAEntry"))))
print("FMEA entries found:", n)
assert n > 0, "No entries found - check the namespace"

conforms, results_graph, results_text = validate(
    data_graph,
    shacl_graph=shacl_graph,
    ont_graph=ont_graph,
    inference="rdfs",
    allow_warnings=True,
)

print("Conforms (with warnings allowed):", conforms)
print("\n--- SHACL Validation Report ---")
print(results_text)
