package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"

	"github.com/jagarkarlo/nostekon/internal/crossservice"
)

func run(args []string, output, problems io.Writer) int {
	if len(args) != 1 {
		fmt.Fprintln(problems, "usage: nostekon-crossservice evidence.json")
		return 2
	}
	file, err := os.Open(args[0])
	if err != nil {
		fmt.Fprintln(problems, err)
		return 2
	}
	defer file.Close()
	source, err := io.ReadAll(io.LimitReader(file, crossservice.MaxBytes+1))
	if err != nil {
		fmt.Fprintln(problems, err)
		return 2
	}
	evidence, err := crossservice.Parse(source)
	if err != nil {
		fmt.Fprintln(problems, err)
		return 2
	}
	review, err := crossservice.Evaluate(evidence)
	if err != nil {
		fmt.Fprintln(problems, err)
		return 2
	}
	if err := json.NewEncoder(output).Encode(review); err != nil {
		fmt.Fprintln(problems, err)
		return 2
	}
	if !review.Passed {
		return 1
	}
	return 0
}

func main() { os.Exit(run(os.Args[1:], os.Stdout, os.Stderr)) }
