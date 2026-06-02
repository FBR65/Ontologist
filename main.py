import os
import json
from typing import List, Optional
from pathlib import Path
from pydantic import BaseModel, Field
from openai import OpenAI
from tika import parser
from rdflib import Graph, Namespace, RDF, RDFS, OWL, URIRef, Literal
from dotenv import load_dotenv

load_dotenv()


# =====================================================================
# 1. SCHRITT: Datenstrukturen (Das Format, das wir vom LLM erwarten)
# =====================================================================

class ConceptClass(BaseModel):
    name: str = Field(description="Technischer Name der Klasse in CamelCase, z.B. 'SoftwareEntwickler' oder 'ITProjekt'")
    label: str = Field(description="Menschlich lesbarer Name der Klasse (z.B. 'Software-Entwickler')")
    parent_class: Optional[str] = Field(None, description="Name der übergeordneten Klasse, falls es eine Hierarchie gibt (z.B. 'Angestellter')")

class ObjectProperty(BaseModel):
    name: str = Field(description="Name der Beziehung, z.B. 'schreibt' oder 'leitet' (am besten klein beginnend)")
    domain: str = Field(description="Die Quell-Klasse (Subjekt), die diese Eigenschaft besitzt (z.B. 'SoftwareEntwickler')")
    range: str = Field(description="Die Ziel-Klasse (Objekt), auf die verwiesen wird (z.B. 'Quellcode')")
    label: str = Field(description="Menschlich lesbare Beschreibung der Beziehung")

class ExtractedOntologySchema(BaseModel):
    classes: List[ConceptClass] = Field(description="Liste aller im Dokument identifizierten Klassen")
    properties: List[ObjectProperty] = Field(description="Liste aller Beziehungen zwischen den Klassen")


# =====================================================================
# 2. SCHRITT: Die Hauptklasse für den Ontologie-Ersteller
# =====================================================================

class AutomatedOntologyBuilder:
    SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".html", ".htm", ".odt", ".pptx", ".xlsx"}

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_id: str,
        base_uri: str = "http://example.org/auto-ontology#",
    ):
        """Initialisiert den Builder mit den Konfigurationswerten aus der .env-Datei."""
        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model_id = model_id
        self.base_uri = base_uri
        self.namespace = Namespace(base_uri)

    def extract_text_from_file(self, file_path: str) -> str:
        """
        Liest mit Apache Tika JEDE beliebige Datei (PDF, Word, TXT, etc.) aus.
        """
        print(f"[Info] Extrahiere Text aus Datei: '{file_path}'...")
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Die Datei {file_path} wurde nicht gefunden.")

        parsed_data = parser.from_file(file_path)
        text = parsed_data.get("content", "")

        if not text or not text.strip():
            raise ValueError(f"Es konnte kein Text aus der Datei {file_path} extrahiert werden.")

        return text.strip()

    def extract_schema_with_llm(self, document_text: str) -> ExtractedOntologySchema:
        """
        Schickt den Text an das LLM und zwingt das Modell über 'Structured Outputs',
        ein sauberes JSON zurückzugeben, das exakt zu unseren Pydantic-Klassen passt.
        """
        print(f"[Info] Analysiere Text mit Modell '{self.model_id}'...")
        system_prompt = (
            "Du bist ein erfahrener Knowledge Engineer. Analysiere den folgenden Text "
            "und extrahiere eine formale Ontologie (Klassen, Hierarchien und deren Relationen). "
            "Erstelle sinnvolle Abstraktionen und Vererbungen (z.B. Manager ist eine Unterklasse von Mitarbeiter), "
            "auch wenn sie nicht explizit wortwörtlich genannt werden."
        )

        try:
            response = self.client.beta.chat.completions.parse(
                model=self.model_id,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"Dokumenten-Text:\n\n{document_text}"},
                ],
                response_format=ExtractedOntologySchema,
            )
            return response.choices[0].message.parsed
        except Exception as e:
            print(f"[Warnung] Structured Outputs nicht verfügbar ({e}). Fallback auf JSON-Modus...")
            response = self.client.chat.completions.create(
                model=self.model_id,
                messages=[
                    {"role": "system", "content": system_prompt + " Antworte IMMER als valides JSON-Objekt."},
                    {"role": "user", "content": f"Dokumenten-Text:\n\n{document_text}"},
                ],
                response_format={"type": "json_object"},
            )
            content = response.choices[0].message.content
            return ExtractedOntologySchema.model_validate_json(content)

    def build_rdf_graph(self, schema: ExtractedOntologySchema) -> Graph:
        """
        Nimmt die JSON-Struktur des LLMs und baut daraus mit 'rdflib' ein echtes RDF/OWL-Modell.
        """
        print("[Info] Generiere RDF/OWL-Graphen...")
        g = Graph()

        g.bind("ex", self.namespace)
        g.bind("owl", OWL)
        g.bind("rdfs", RDFS)

        for cls in schema.classes:
            class_ref = URIRef(self.namespace + cls.name)
            g.add((class_ref, RDF.type, OWL.Class))
            g.add((class_ref, RDFS.label, Literal(cls.label, lang="de")))

            if cls.parent_class:
                parent_ref = URIRef(self.namespace + cls.parent_class)
                g.add((class_ref, RDFS.subClassOf, parent_ref))

        for prop in schema.properties:
            prop_ref = URIRef(self.namespace + prop.name)
            domain_ref = URIRef(self.namespace + prop.domain)
            range_ref = URIRef(self.namespace + prop.range)

            g.add((prop_ref, RDF.type, OWL.ObjectProperty))
            g.add((prop_ref, RDFS.label, Literal(prop.label, lang="de")))
            g.add((prop_ref, RDFS.domain, domain_ref))
            g.add((prop_ref, RDFS.range, range_ref))

        return g

    def process_file(self, input_filepath: str, output_filepath_base: str) -> None:
        """Verarbeitet eine einzelne Datei und speichert die Ontologie als .ttl und .owl."""
        document_text = self.extract_text_from_file(input_filepath)
        extracted_schema = self.extract_schema_with_llm(document_text)
        rdf_graph = self.build_rdf_graph(extracted_schema)

        ttl_path = f"{output_filepath_base}.ttl"
        print(f"[Info] Speichere Format 1: '{ttl_path}' (Turtle)...")
        rdf_graph.serialize(destination=ttl_path, format="turtle")

        owl_path = f"{output_filepath_base}.owl"
        print(f"[Info] Speichere Format 2: '{owl_path}' (RDF/XML)...")
        rdf_graph.serialize(destination=owl_path, format="xml")

    def process_directory(self, input_directory: str, output_directory: str) -> None:
        """
        Verarbeitet alle unterstützten Dateien in einem Verzeichnis.
        """
        in_dir = Path(input_directory)
        if not in_dir.is_dir():
            raise NotADirectoryError(f"'{input_directory}' ist kein gültiges Verzeichnis.")

        out_dir = Path(output_directory)
        out_dir.mkdir(parents=True, exist_ok=True)

        files = sorted(
            f for f in in_dir.iterdir()
            if f.is_file() and f.suffix.lower() in self.SUPPORTED_EXTENSIONS
        )

        if not files:
            print(f"[Warnung] Keine unterstützten Dateien in '{in_dir}' gefunden.")
            return

        print(f"[Info] {len(files)} Datei(en) gefunden. Starte Verarbeitung...\n")

        for idx, file_path in enumerate(files, start=1):
            print(f"\n=== Datei {idx}/{len(files)}: {file_path.name} ===")
            try:
                output_base = str(out_dir / file_path.stem)
                self.process_file(str(file_path), output_base)
            except Exception as e:
                print(f"[Fehler] Verarbeitung von '{file_path.name}' fehlgeschlagen: {e}")

        print(f"\n[Erfolg] Verarbeitung abgeschlossen. Ontologien gespeichert in '{out_dir}'.")


# =====================================================================
# 3. SCHRITT: Ausführung
# =====================================================================

def load_config() -> dict:
    """Lädt die Konfiguration aus der .env-Datei."""
    api_key = os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model_id = os.getenv("OPENAI_MODEL_ID", "gpt-4o-mini")
    base_uri = os.getenv("ONTOLOGY_BASE_URI", "http://example.org/auto-ontology#")
    input_directory = os.getenv("INPUT_DIRECTORY", "./input")
    output_directory = os.getenv("OUTPUT_DIRECTORY", "./output")

    if not api_key or api_key == "sk-your-api-key-here":
        raise ValueError(
            "Kein gültiger OPENAI_API_KEY in der .env-Datei gesetzt. "
            "Bitte kopiere .env.example zu .env und trage deinen Key ein."
        )

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model_id": model_id,
        "base_uri": base_uri,
        "input_directory": input_directory,
        "output_directory": output_directory,
    }


if __name__ == "__main__":
    try:
        config = load_config()
    except ValueError as e:
        print(f"[Fehler] {e}")
    else:
        builder = AutomatedOntologyBuilder(
            api_key=config["api_key"],
            base_url=config["base_url"],
            model_id=config["model_id"],
            base_uri=config["base_uri"],
        )

        in_dir = config["input_directory"]
        out_dir = config["output_directory"]

        if not os.path.exists(in_dir):
            os.makedirs(in_dir, exist_ok=True)
            print(f"[Info] Eingabeverzeichnis '{in_dir}' wurde erstellt. Lege dort Dateien ab und starte erneut.")
        else:
            builder.process_directory(in_dir, out_dir)
