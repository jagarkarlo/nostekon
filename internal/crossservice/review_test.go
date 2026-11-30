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
