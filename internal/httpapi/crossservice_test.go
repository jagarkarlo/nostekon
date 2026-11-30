package httpapi

import (
	"net/http/httptest"
	"strings"
	"testing"
)

func TestCrossServiceReview(t *testing.T) {
	for _, test := range []struct {
		body, contentType string
		status            int
	}{
		{`{"version":1,"scenario":"missing","expectedDocuments":1,"databaseHealthy":true,"objectStoreHealthy":true,"databaseRestored":true,"objectsRestored":true,"documents":[{"id":1,"key":"a","sha256":"` + strings.Repeat("a", 64) + `","bytes":1}],"objects":[]}`, "application/json", 200},
		{`{}`, "application/json", 422},
		{`{}`, "text/plain", 415},
		{strings.Repeat(" ", (1<<20)+1), "application/json", 413},
	} {
		request := httptest.NewRequest("POST", "/api/v1/cross-service/review", strings.NewReader(test.body))
		request.Header.Set("Content-Type", test.contentType)
		response := httptest.NewRecorder()
		NewHandler().ServeHTTP(response, request)
		if response.Code != test.status {
			t.Fatalf("want %d got %d: %s", test.status, response.Code, response.Body.String())
		}
		if test.status == 200 && (!strings.Contains(response.Body.String(), `"passed":false`) || !strings.Contains(response.Body.String(), `missing-object`)) {
			t.Fatal(response.Body.String())
		}
	}
}
