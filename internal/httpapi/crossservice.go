package httpapi

import (
	"errors"
	"io"
	"mime"
	"net/http"

	"github.com/jagarkarlo/nostekon/internal/crossservice"
)

func crossServiceReviewHandler(writer http.ResponseWriter, request *http.Request) {
	problem := func(status int, message string) { writeJSON(writer, status, reportProblem{Errors: []string{message}}) }
	mediaType, _, err := mime.ParseMediaType(request.Header.Get("Content-Type"))
	if err != nil || mediaType != "application/json" {
		problem(http.StatusUnsupportedMediaType, "Content-Type must be application/json")
		return
	}
	select {
	case reportSlots <- struct{}{}:
		defer func() { <-reportSlots }()
	default:
		writer.Header().Set("Retry-After", "1")
		problem(http.StatusServiceUnavailable, "review capacity reached")
		return
	}
	source, err := io.ReadAll(http.MaxBytesReader(writer, request.Body, crossservice.MaxBytes))
	if err != nil {
		var oversized *http.MaxBytesError
		if errors.As(err, &oversized) {
			problem(http.StatusRequestEntityTooLarge, "evidence exceeds 1 MiB")
		} else {
			problem(http.StatusBadRequest, "could not read evidence")
		}
		return
	}
	evidence, err := crossservice.Parse(source)
	if err != nil {
		problem(http.StatusUnprocessableEntity, err.Error())
		return
	}
	review, err := crossservice.Evaluate(evidence)
	if err != nil {
		problem(http.StatusUnprocessableEntity, err.Error())
		return
	}
	writeJSON(writer, http.StatusOK, review)
}
