package crossservice

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestAdmissionAndFailedBaselines(t *testing.T) {
	evidence := Evidence{Version: 1, Scenario: "empty", ExpectedDocuments: 1, Documents: []Document{}, Objects: []Object{}}
	review, err := Evaluate(evidence)
	if err != nil || review.Passed || review.HealthPassed || review.RestorePassed || review.RowCountPassed {
		t.Fatalf("failed baselines passed: %+v %v", review, err)
	}
	evidence.Objects = []Object{{Key: "same", SHA256: strings.Repeat("a", 64)}, {Key: "same", SHA256: strings.Repeat("a", 64)}}
	if _, err := Evaluate(evidence); err == nil {
		t.Fatal("accepted duplicate object")
	}
	evidence.Objects = []Object{}
	source, _ := json.Marshal(evidence)
	if _, err := Parse(source); err != nil {
		t.Fatal(err)
	}
	for _, source := range []string{
		`{}`, string(source) + `{}`, strings.Replace(string(source), `"version":1`, `"version":1,"version":1`, 1),
		strings.Replace(string(source), `"databaseHealthy":false,`, "", 1),
		strings.Replace(string(source), `"objects":[]`, `"objects":null`, 1),
		strings.Replace(string(source), `"version":1`, `"version":1,"surprise":true`, 1),
	} {
		if _, err := Parse([]byte(source)); err == nil {
			t.Fatalf("accepted invalid evidence: %s", source)
		}
	}
	if _, err := Parse(append(source, 0xff)); err == nil || !strings.Contains(err.Error(), "UTF-8") {
		t.Fatalf("invalid UTF-8 must be reported as such, got %v", err)
	}
}

func freshnessEvidence(document Document, contract *Freshness) Evidence {
	return Evidence{Version: 1, Scenario: "freshness", ExpectedDocuments: 1, DatabaseHealthy: true, ObjectStoreHealthy: true, DatabaseRestored: true, ObjectsRestored: true,
		Documents: []Document{document}, Objects: []Object{{Key: document.Key, SHA256: document.SHA256, Bytes: document.Bytes}}, Freshness: contract}
}

func TestFreshnessDetectsMutuallyConsistentOutdatedRestore(t *testing.T) {
	early, current, future := strings.Repeat("a", 64), strings.Repeat("b", 64), strings.Repeat("c", 64)
	contract := &Freshness{RecoveryTarget: "2026-11-30T10:10:00Z", Acknowledged: []Acknowledgement{
		{Key: "manual.txt", SHA256: early, Bytes: 12, AcknowledgedAt: "2026-11-30T10:00:00Z"},
		{Key: "manual.txt", SHA256: current, Bytes: 12, AcknowledgedAt: "2026-11-30T10:05:00+00:00"},
		{Key: "manual.txt", SHA256: future, Bytes: 12, AcknowledgedAt: "2026-11-30T10:20:00Z"},
		{Key: "invoice.txt", SHA256: early, Bytes: 9, AcknowledgedAt: "2026-11-30T10:30:00Z"},
	}}
	for _, test := range []struct {
		name, digest, want string
	}{
		{"latest before target", current, ""},
		{"superseded revision", early, "outdated-record"},
		{"written after target", future, "unexpected-revision"},
		{"never acknowledged", strings.Repeat("d", 64), "unexpected-revision"},
	} {
		t.Run(test.name, func(t *testing.T) {
			review, err := Evaluate(freshnessEvidence(Document{ID: 1, Key: "manual.txt", SHA256: test.digest, Bytes: 12}, contract))
			if err != nil {
				t.Fatal(err)
			}
			if !review.Consistent || !review.FreshnessChecked {
				t.Fatalf("mutually consistent pair must be checked for freshness only: %+v", review)
			}
			if test.want == "" {
				if !review.Fresh || !review.Passed || len(review.FreshnessFindings) != 0 {
					t.Fatalf("current restore rejected: %+v", review)
				}
			} else if review.Fresh || review.Passed || len(review.FreshnessFindings) != 1 || review.FreshnessFindings[0].Code != test.want {
				t.Fatalf("want %s, got %+v", test.want, review)
			}
		})
	}
	lost := *contract
	lost.Acknowledged = append([]Acknowledgement{{Key: "invoice.txt", SHA256: early, Bytes: 9, AcknowledgedAt: "2026-11-30T10:01:00Z"}}, contract.Acknowledged...)
	review, err := Evaluate(freshnessEvidence(Document{ID: 1, Key: "manual.txt", SHA256: current, Bytes: 12}, &lost))
	if err != nil || review.Passed || len(review.FreshnessFindings) != 1 || review.FreshnessFindings[0].Code != "lost-record" || review.FreshnessFindings[0].Key != "invoice.txt" {
		t.Fatalf("lost acknowledged record not reported: %+v %v", review, err)
	}
}

func TestFreshnessIsOptionalAndStrict(t *testing.T) {
	digest := strings.Repeat("a", 64)
	document := Document{ID: 1, Key: "manual.txt", SHA256: digest, Bytes: 12}
	review, err := Evaluate(freshnessEvidence(document, nil))
	if err != nil || !review.Passed || review.FreshnessChecked || review.Fresh || review.FreshnessFindings == nil {
		t.Fatalf("evidence without a contract must pass without claiming freshness: %+v %v", review, err)
	}
	valid := Acknowledgement{Key: "manual.txt", SHA256: digest, Bytes: 12, AcknowledgedAt: "2026-11-30T10:00:00Z"}
	for name, contract := range map[string]Freshness{
		"empty":           {RecoveryTarget: "2026-11-30T10:00:00Z", Acknowledged: []Acknowledgement{}},
		"bad target":      {RecoveryTarget: "yesterday", Acknowledged: []Acknowledgement{valid}},
		"no offset":       {RecoveryTarget: "2026-11-30T10:00:00", Acknowledged: []Acknowledgement{valid}},
		"bad digest":      {RecoveryTarget: "2026-11-30T10:00:00Z", Acknowledged: []Acknowledgement{{Key: "manual.txt", SHA256: "x", Bytes: 1, AcknowledgedAt: valid.AcknowledgedAt}}},
		"ambiguous order": {RecoveryTarget: "2026-11-30T10:00:00Z", Acknowledged: []Acknowledgement{valid, {Key: "manual.txt", SHA256: strings.Repeat("b", 64), Bytes: 12, AcknowledgedAt: "2026-11-30T11:00:00+01:00"}}},
	} {
		contract := contract
		if _, err := Evaluate(freshnessEvidence(document, &contract)); err == nil {
			t.Fatalf("%s: accepted invalid freshness contract", name)
		}
	}
	source, _ := json.Marshal(freshnessEvidence(document, &Freshness{RecoveryTarget: "2026-11-30T10:00:00Z", Acknowledged: []Acknowledgement{valid}}))
	if _, err := Parse(source); err != nil {
		t.Fatal(err)
	}
	for _, altered := range []string{
		strings.Replace(string(source), `"acknowledgedAt":"2026-11-30T10:00:00Z"`, `"acknowledgedAt":null`, 1),
		strings.Replace(string(source), `"recoveryTarget":"2026-11-30T10:00:00Z",`, "", 1),
		strings.Replace(string(source), `"recoveryTarget"`, `"surprise":1,"recoveryTarget"`, 1),
		strings.Replace(string(source), `"freshness":{`, `"freshness":null,"x":{`, 1),
	} {
		if _, err := Parse([]byte(altered)); err == nil {
			t.Fatalf("accepted invalid freshness evidence: %s", altered)
		}
	}
}

func TestReviewDetectsDefectsDespiteHealthyServices(t *testing.T) {
	digest := strings.Repeat("a", 64)
	for _, test := range []struct {
		name    string
		objects []Object
		want    string
	}{
		{"consistent", []Object{{Key: "manual.txt", SHA256: digest, Bytes: 12}}, ""},
		{"missing", []Object{}, "missing-object"},
		{"stale", []Object{{Key: "manual.txt", SHA256: strings.Repeat("b", 64), Bytes: 12}}, "content-mismatch"},
		{"orphan", []Object{{Key: "manual.txt", SHA256: digest, Bytes: 12}, {Key: "orphan.txt", SHA256: digest, Bytes: 12}}, "orphan-object"},
	} {
		t.Run(test.name, func(t *testing.T) {
			evidence := Evidence{Version: 1, Scenario: test.name, ExpectedDocuments: 1, DatabaseHealthy: true, ObjectStoreHealthy: true, DatabaseRestored: true, ObjectsRestored: true,
				Documents: []Document{{ID: 1, Key: "manual.txt", SHA256: digest, Bytes: 12}}, Objects: test.objects}
			review, err := Evaluate(evidence)
			if err != nil {
				t.Fatal(err)
			}
			if !review.RestorePassed || !review.HealthPassed || !review.RowCountPassed {
				t.Fatalf("baseline unexpectedly failed: %+v", review)
			}
			if test.want == "" {
				if !review.Consistent || len(review.Findings) != 0 {
					t.Fatalf("clean fixture rejected: %+v", review)
				}
			} else if review.Consistent || len(review.Findings) != 1 || review.Findings[0].Code != test.want {
				t.Fatalf("want %s finding, got %+v", test.want, review)
			}
		})
	}
}
