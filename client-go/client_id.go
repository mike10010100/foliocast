package main

import (
	"crypto/rand"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	// ClientIDConfigFile is the persistent hidden path on Kindle storage.
	ClientIDConfigFile = "/mnt/us/documents/.foliocast_client_id.txt"
	// SystemClientIDConfigFile is the persistent path in Kindle system folder.
	SystemClientIDConfigFile = "/mnt/us/system/foliocast_client_id.txt"
	// FallbackClientIDConfigFile is the temporary path fallback for host testing.
	FallbackClientIDConfigFile = "/tmp/foliocast_client_id.txt"
)

// uuidReader provides random bytes for UUID generation. Overridable in tests.
var uuidReader io.Reader = rand.Reader

func generateUUID() string {
	var b [16]byte
	if _, err := io.ReadFull(uuidReader, b[:]); err != nil {
		return fmt.Sprintf("fallback-%016x", time.Now().UnixNano())
	}
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%08x-%04x-%04x-%04x-%012x",
		b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

// ResolveClientID determines the unique client identifier using a prioritized strategy.
func ResolveClientID(
	lipcGetter func(prop, key string) string,
	readFile func(string) ([]byte, error),
	writeFile func(string, []byte, os.FileMode) error,
) string {
	if lipcGetter != nil {
		if serial := strings.TrimSpace(lipcGetter("com.lab126.system", "serialNumber")); serial != "" {
			return serial
		}
	}

	if readFile != nil {
		for _, p := range []string{ClientIDConfigFile, SystemClientIDConfigFile, FallbackClientIDConfigFile} {
			if data, err := readFile(p); err == nil {
				if id := strings.TrimSpace(string(data)); id != "" {
					return id
				}
			}
		}
	}

	id := generateUUID()

	if writeFile != nil {
		_ = osMkdirAll(filepath.Dir(ClientIDConfigFile), 0755)
		if err := writeFile(ClientIDConfigFile, []byte(id+"\n"), 0644); err != nil {
			_ = osMkdirAll(filepath.Dir(FallbackClientIDConfigFile), 0755)
			_ = writeFile(FallbackClientIDConfigFile, []byte(id+"\n"), 0644)
		}
	}

	return id
}

// GetClientID obtains the client ID using production system calls.
var GetClientID = func() string {
	return ResolveClientID(lipcGet, osReadFile, osWriteFile)
}
