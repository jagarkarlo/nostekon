package crossservice

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"unicode/utf8"
)

const MaxBytes = 1 << 20
const MaxItems = 1000

type Document struct {
	ID     int    `json:"id"`
	Key    string `json:"key"`
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

type Object struct {
	Key    string `json:"key"`
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

type Evidence struct {
	Version            int        `json:"version"`
	Scenario           string     `json:"scenario"`
	ExpectedDocuments  int        `json:"expectedDocuments"`
	DatabaseHealthy    bool       `json:"databaseHealthy"`
	ObjectStoreHealthy bool       `json:"objectStoreHealthy"`
	DatabaseRestored   bool       `json:"databaseRestored"`
	ObjectsRestored    bool       `json:"objectsRestored"`
	Documents          []Document `json:"documents"`
	Objects            []Object   `json:"objects"`
}

type Finding struct {
	Code   string `json:"code"`
	Key    string `json:"key"`
	Detail string `json:"detail"`
}

type Review struct {
	RestorePassed  bool      `json:"restorePassed"`
	HealthPassed   bool      `json:"healthPassed"`
	RowCountPassed bool      `json:"rowCountPassed"`
	Consistent     bool      `json:"consistent"`
	Passed         bool      `json:"passed"`
	Findings       []Finding `json:"findings"`
}

func Parse(source []byte) (Evidence, error) {
	var evidence Evidence
	if len(source) > MaxBytes {
		return evidence, fmt.Errorf("evidence exceeds 1 MiB")
	}
	if !utf8.Valid(source) {
		return evidence, fmt.Errorf("evidence is not valid UTF-8")
	}
	if err := uniqueKeys(json.NewDecoder(bytes.NewReader(source)), 0); err != nil {
		return evidence, err
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(source, &fields); err != nil {
		return evidence, err
	}
	for _, key := range []string{"version", "scenario", "expectedDocuments", "databaseHealthy", "objectStoreHealthy", "databaseRestored", "objectsRestored", "documents", "objects"} {
		if value, exists := fields[key]; !exists || bytes.Equal(bytes.TrimSpace(value), []byte("null")) {
			return evidence, fmt.Errorf("missing or null %s", key)
		}
	}
	for _, key := range []string{"documents", "objects"} {
		var items []map[string]json.RawMessage
		if err := json.Unmarshal(fields[key], &items); err != nil {
			return evidence, err
		}
		if len(items) > MaxItems {
			return evidence, fmt.Errorf("too many %s", key)
		}
		for _, item := range items {
			required := []string{"key", "sha256", "bytes"}
			if key == "documents" {
				required = append(required, "id")
			}
			for _, field := range required {
				if value, exists := item[field]; !exists || bytes.Equal(bytes.TrimSpace(value), []byte("null")) {
					return evidence, fmt.Errorf("missing or null %s metadata", field)
				}
			}
		}
	}
	decoder := json.NewDecoder(bytes.NewReader(source))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&evidence); err != nil {
		return evidence, err
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		return evidence, fmt.Errorf("expected one JSON document")
	}
	if _, err := Evaluate(evidence); err != nil {
		return evidence, err
	}
	return evidence, nil
}

func uniqueKeys(decoder *json.Decoder, depth int) error {
	if depth > 12 {
		return fmt.Errorf("JSON nesting exceeds limit")
	}
	token, err := decoder.Token()
	if err != nil {
		return err
	}
	delimiter, compound := token.(json.Delim)
	if !compound {
		return nil
	}
	seen := map[string]bool{}
	for decoder.More() {
		if delimiter == '{' {
			keyToken, err := decoder.Token()
			if err != nil {
				return err
			}
			key, ok := keyToken.(string)
			if !ok || seen[key] {
				return fmt.Errorf("duplicate or invalid JSON key")
			}
			seen[key] = true
		}
		if err := uniqueKeys(decoder, depth+1); err != nil {
			return err
		}
	}
	_, err = decoder.Token()
	return err
}

func validObject(key, digest string, size int64) bool {
	decoded, err := hex.DecodeString(digest)
	return key != "" && len(key) <= 256 && !strings.ContainsAny(key, "\x00\r\n") && err == nil && len(decoded) == 32 && digest == strings.ToLower(digest) && size >= 0 && size <= 64<<20
}

func Evaluate(evidence Evidence) (Review, error) {
	review := Review{Findings: []Finding{}}
	if evidence.Version != 1 || evidence.Scenario == "" || len(evidence.Scenario) > 100 || evidence.ExpectedDocuments < 1 || evidence.ExpectedDocuments > MaxItems || evidence.Documents == nil || evidence.Objects == nil || len(evidence.Documents) > MaxItems || len(evidence.Objects) > MaxItems {
		return review, fmt.Errorf("expected version 1, scenario, 1..1000 expected documents and bounded document/object arrays")
	}
	objects := make(map[string]Object, len(evidence.Objects))
	for _, object := range evidence.Objects {
		if !validObject(object.Key, object.SHA256, object.Bytes) {
			return review, fmt.Errorf("invalid object metadata")
		}
		if _, exists := objects[object.Key]; exists {
			return review, fmt.Errorf("duplicate object key")
		}
		objects[object.Key] = object
	}
	ids := make(map[int]bool)
	keys := make(map[string]bool)
	for _, document := range evidence.Documents {
		if document.ID < 1 || ids[document.ID] || keys[document.Key] || !validObject(document.Key, document.SHA256, document.Bytes) {
			return review, fmt.Errorf("invalid or duplicate document metadata")
		}
		ids[document.ID], keys[document.Key] = true, true
		object, exists := objects[document.Key]
		if !exists {
			review.Findings = append(review.Findings, Finding{"missing-object", document.Key, "Database document references an absent object."})
		} else if object.SHA256 != document.SHA256 || object.Bytes != document.Bytes {
			review.Findings = append(review.Findings, Finding{"content-mismatch", document.Key, "Object bytes do not match the digest and size recorded in PostgreSQL."})
		}
	}
	for _, object := range evidence.Objects {
		if !keys[object.Key] {
			review.Findings = append(review.Findings, Finding{"orphan-object", object.Key, "Object has no database document in this application's one-to-one contract."})
		}
	}
	review.RestorePassed = evidence.DatabaseRestored && evidence.ObjectsRestored
	review.HealthPassed = evidence.DatabaseHealthy && evidence.ObjectStoreHealthy
	review.RowCountPassed = len(evidence.Documents) == evidence.ExpectedDocuments
	review.Consistent = len(review.Findings) == 0
	review.Passed = review.RestorePassed && review.HealthPassed && review.RowCountPassed && review.Consistent
	return review, nil
}
