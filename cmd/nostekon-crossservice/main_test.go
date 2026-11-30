package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/jagarkarlo/nostekon/internal/crossservice"
)

func writeEvidence(t *testing.T, objects []crossservice.Object) string {
	t.Helper()
	digest := strings.Repeat("a", 64)
	evidence := crossservice.Evidence{Version: 1, Scenario: "cli", ExpectedDocuments: 1,
		DatabaseHealthy: true, ObjectStoreHealthy: true, DatabaseRestored: true, ObjectsRestored: true,
		Documents: []crossservice.Document{{ID: 1, Key: "manual.txt", SHA256: digest, Bytes: 12}}, Objects: objects}
	data, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "evidence.json")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestExitCodesSeparateVerdictFromInvalidInput(t *testing.T) {
	consistent := writeEvidence(t, []crossservice.Object{{Key: "manual.txt", SHA256: strings.Repeat("a", 64), Bytes: 12}})
	missing := writeEvidence(t, []crossservice.Object{})
	invalid := filepath.Join(t.TempDir(), "invalid.json")
	if err := os.WriteFile(invalid, []byte("{\"version\":1}\xff"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		name string
		args []string
		want int
	}{
		{"consistent", []string{consistent}, 0},
		{"failed evidence", []string{missing}, 1},
		{"usage", nil, 2},
		{"absent file", []string{filepath.Join(t.TempDir(), "absent.json")}, 2},
		{"invalid UTF-8", []string{invalid}, 2},
	} {
		t.Run(test.name, func(t *testing.T) {
			var stdout, stderr bytes.Buffer
			if code := run(test.args, &stdout, &stderr); code != test.want {
				t.Fatalf("exit = %d, want %d; stderr=%s", code, test.want, stderr.String())
			}
			if test.want == 2 && (stdout.Len() != 0 || stderr.Len() == 0) {
				t.Fatalf("invalid input must report only on stderr: stdout=%q stderr=%q", stdout.String(), stderr.String())
			}
			if test.want < 2 {
				var review crossservice.Review
				if err := json.Unmarshal(stdout.Bytes(), &review); err != nil || review.Passed != (test.want == 0) {
					t.Fatalf("review=%+v err=%v", review, err)
				}
			}
		})
	}
}
