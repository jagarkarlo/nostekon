package crossservice

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"strings"
	"time"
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

// Acknowledgement is a document revision the application confirmed, recorded outside both stores.
type Acknowledgement struct {
	Key            string `json:"key"`
	SHA256         string `json:"sha256"`
	Bytes          int64  `json:"bytes"`
	AcknowledgedAt string `json:"acknowledgedAt"`
}

type Freshness struct {
	RecoveryTarget string            `json:"recoveryTarget"`
	Acknowledged   []Acknowledgement `json:"acknowledged"`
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
	Freshness          *Freshness `json:"freshness,omitempty"`
}

type Finding struct {
	Code   string `json:"code"`
	Key    string `json:"key"`
	Detail string `json:"detail"`
}

// CrossStoreRPO measures acknowledged-revision loss and point-in-time holes across both stores.
type CrossStoreRPO struct {
	Seconds           float64  `json:"seconds"`
	Acknowledged      int      `json:"acknowledged"`
	Recovered         int      `json:"recovered"`
	Lost              int      `json:"lost"`
	Holes             int      `json:"holes"`
	Consistent        bool     `json:"consistent"`
	RecoveryPoint     *string  `json:"recoveryPoint"`
	FirstLostAt       *string  `json:"firstLostAt"`
	ResolutionSeconds *float64 `json:"resolutionSeconds"`
}

type Review struct {
	RestorePassed     bool           `json:"restorePassed"`
	HealthPassed      bool           `json:"healthPassed"`
	RowCountPassed    bool           `json:"rowCountPassed"`
	Consistent        bool           `json:"consistent"`
	FreshnessChecked  bool           `json:"freshnessChecked"`
	Fresh             bool           `json:"fresh"`
	Passed            bool           `json:"passed"`
	RPO               *CrossStoreRPO `json:"rpo,omitempty"`
	Findings          []Finding      `json:"findings"`
	FreshnessFindings []Finding      `json:"freshnessFindings"`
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
		required := []string{"key", "sha256", "bytes"}
		if key == "documents" {
			required = append(required, "id")
		}
		if err := requireItemFields(fields[key], key, required); err != nil {
			return evidence, err
		}
	}
	if value, exists := fields["freshness"]; exists {
		var contract map[string]json.RawMessage
		if isNull(value) || json.Unmarshal(value, &contract) != nil || contract == nil {
			return evidence, fmt.Errorf("freshness must be an object when present")
		}
		for _, key := range []string{"recoveryTarget", "acknowledged"} {
			if value, exists := contract[key]; !exists || isNull(value) {
				return evidence, fmt.Errorf("missing or null freshness %s", key)
			}
		}
		if err := requireItemFields(contract["acknowledged"], "acknowledged", []string{"key", "sha256", "bytes", "acknowledgedAt"}); err != nil {
			return evidence, err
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

func isNull(value json.RawMessage) bool {
	return bytes.Equal(bytes.TrimSpace(value), []byte("null"))
}

func requireItemFields(source json.RawMessage, name string, required []string) error {
	var items []map[string]json.RawMessage
	if err := json.Unmarshal(source, &items); err != nil {
		return err
	}
	if len(items) > MaxItems {
		return fmt.Errorf("too many %s", name)
	}
	for _, item := range items {
		for _, field := range required {
			if value, exists := item[field]; !exists || isNull(value) {
				return fmt.Errorf("missing or null %s metadata", field)
			}
		}
	}
	return nil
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
	review := Review{Findings: []Finding{}, FreshnessFindings: []Finding{}}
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
	if evidence.Freshness != nil {
		if err := evaluateFreshness(evidence, objects, &review); err != nil {
			return Review{Findings: []Finding{}, FreshnessFindings: []Finding{}}, err
		}
	}
	review.RestorePassed = evidence.DatabaseRestored && evidence.ObjectsRestored
	review.HealthPassed = evidence.DatabaseHealthy && evidence.ObjectStoreHealthy
	review.RowCountPassed = len(evidence.Documents) == evidence.ExpectedDocuments
	review.Consistent = len(review.Findings) == 0
	review.Passed = review.RestorePassed && review.HealthPassed && review.RowCountPassed && review.Consistent && (!review.FreshnessChecked || review.Fresh)
	return review, nil
}

func parseTimestamp(value string) (time.Time, error) {
	moment, err := time.Parse(time.RFC3339Nano, value)
	if err != nil || len(value) > 40 {
		return time.Time{}, fmt.Errorf("freshness timestamps must be RFC 3339")
	}
	return moment, nil
}

type revision struct {
	at     time.Time
	sha256 string
	bytes  int64
}

type acknowledgedEvent struct {
	key string
	at  time.Time
}

// evaluateFreshness compares each restored record with the latest revision acknowledged by the recovery target.
func evaluateFreshness(evidence Evidence, objects map[string]Object, review *Review) error {
	contract := evidence.Freshness
	target, err := parseTimestamp(contract.RecoveryTarget)
	if err != nil {
		return err
	}
	if len(contract.Acknowledged) < 1 || len(contract.Acknowledged) > MaxItems {
		return fmt.Errorf("freshness requires 1..1000 acknowledged revisions")
	}
	history := map[string][]revision{}
	var order []string
	var events []acknowledgedEvent
	for _, acknowledgement := range contract.Acknowledged {
		if !validObject(acknowledgement.Key, acknowledgement.SHA256, acknowledgement.Bytes) {
			return fmt.Errorf("invalid acknowledged revision metadata")
		}
		at, err := parseTimestamp(acknowledgement.AcknowledgedAt)
		if err != nil {
			return err
		}
		if _, seen := history[acknowledgement.Key]; !seen {
			order = append(order, acknowledgement.Key)
		}
		for _, existing := range history[acknowledgement.Key] {
			if existing.at.Equal(at) {
				return fmt.Errorf("ambiguous revision order for %q", acknowledgement.Key)
			}
		}
		history[acknowledgement.Key] = append(history[acknowledgement.Key], revision{at, acknowledgement.SHA256, acknowledgement.Bytes})
		if !at.After(target) {
			events = append(events, acknowledgedEvent{acknowledgement.Key, at})
		}
	}
	latest := map[string]revision{}
	for key, revisions := range history {
		for _, candidate := range revisions {
			if current, exists := latest[key]; !candidate.at.After(target) && (!exists || candidate.at.After(current.at)) {
				latest[key] = candidate
			}
		}
	}
	documentsByKey := make(map[string]Document, len(evidence.Documents))
	for _, document := range evidence.Documents {
		documentsByKey[document.Key] = document
		expected, exists := latest[document.Key]
		if exists && expected.sha256 == document.SHA256 && expected.bytes == document.Bytes {
			continue
		}
		superseded := false
		for _, candidate := range history[document.Key] {
			superseded = superseded || (exists && candidate.at.Before(expected.at) && candidate.sha256 == document.SHA256 && candidate.bytes == document.Bytes)
		}
		if superseded {
			review.FreshnessFindings = append(review.FreshnessFindings, Finding{"outdated-record", document.Key, "Restored record matches a revision superseded before the recovery target."})
		} else {
			review.FreshnessFindings = append(review.FreshnessFindings, Finding{"unexpected-revision", document.Key, "Restored record matches no revision acknowledged at or before the recovery target."})
		}
	}
	for _, key := range order {
		if _, due := latest[key]; due && len(documentsByKey[key].Key) == 0 {
			review.FreshnessFindings = append(review.FreshnessFindings, Finding{"lost-record", key, "A revision acknowledged by the recovery target has no restored record."})
		}
	}
	review.RPO = measureCrossStoreRPO(documentsByKey, objects, history, events, target)
	review.FreshnessChecked = true
	review.Fresh = len(review.FreshnessFindings) == 0
	return nil
}

func measureCrossStoreRPO(documents map[string]Document, objects map[string]Object, history map[string][]revision, events []acknowledgedEvent, target time.Time) *CrossStoreRPO {
	sort.Slice(events, func(left, right int) bool {
		if !events[left].at.Equal(events[right].at) {
			return events[left].at.Before(events[right].at)
		}
		return events[left].key < events[right].key
	})
	jointRecoveredAt := map[string]time.Time{}
	for key, revisions := range history {
		document, hasDoc := documents[key]
		object, hasObj := objects[key]
		if !hasDoc || !hasObj || document.SHA256 != object.SHA256 || document.Bytes != object.Bytes {
			continue
		}
		for _, candidate := range revisions {
			if current, ok := jointRecoveredAt[key]; !candidate.at.After(target) && candidate.sha256 == document.SHA256 && candidate.bytes == document.Bytes && (!ok || candidate.at.After(current)) {
				jointRecoveredAt[key] = candidate.at
			}
		}
	}
	recovered := make([]bool, len(events))
	prefix, lastRecovered, firstLost, lost := len(events), -1, -1, 0
	for index, event := range events {
		at, ok := jointRecoveredAt[event.key]
		recovered[index] = ok && !event.at.After(at)
		if recovered[index] {
			lastRecovered = index
			continue
		}
		lost++
		if firstLost < 0 {
			firstLost, prefix = index, index
		}
	}
	holes := 0
	for index, ok := range recovered {
		if !ok && index < lastRecovered {
			holes++
		}
	}
	result := &CrossStoreRPO{
		Acknowledged: len(events),
		Recovered:    len(events) - lost,
		Lost:         lost,
		Holes:        holes,
		Consistent:   holes == 0,
	}
	if prefix > 0 {
		point := events[prefix-1].at.UTC().Format(time.RFC3339Nano)
		result.RecoveryPoint = &point
	}
	if firstLost >= 0 {
		first := events[firstLost].at.UTC().Format(time.RFC3339Nano)
		result.FirstLostAt = &first
	}
	if prefix > 0 && firstLost >= 0 {
		gap := events[firstLost].at.Sub(events[prefix-1].at).Seconds()
		result.ResolutionSeconds = &gap
	}
	switch {
	case lost == 0:
		result.Seconds = 0
	case prefix > 0:
		result.Seconds = target.Sub(events[prefix-1].at).Seconds()
	default:
		result.Seconds = target.Sub(events[0].at).Seconds()
	}
	return result
}
