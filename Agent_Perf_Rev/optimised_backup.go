package main

import (
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"runtime"
	_ "net/http/pprof"
	"sync"
	"time"
)

type Item struct {
	Key   string `json:"key"`
	Value string `json:"value"`
}

var (
	store = map[string]string{}

	// Deliberately naive:
	// one lock protects everything.
	mu sync.Mutex

	// Deliberately naive:
	// synchronous audit logging.
	auditFile *os.File
)

func getItem(w http.ResponseWriter, r *http.Request) {
	key := r.URL.Query().Get("key")

	//start := time.Now()

	// Critical section: ONLY the shared map access.
	mu.Lock()
	value, ok := store[key]
	mu.Unlock()

	// Audit write moved outside the lock.
	// Safe: Fprintf formats the whole line into a buffer, then
	// issues one Write; O_APPEND writes on *os.File are safe for
	// concurrent use, so no data race and no mid-line interleaving.
	fmt.Fprintf(
		auditFile,
		"GET key=%s found=%t ts=%d\n",
		key,
		ok,
		time.Now().UnixNano(),
	)

	if !ok {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}

	json.NewEncoder(w).Encode(Item{
		Key:   key,
		Value: value,
	})

	//removed for optimisation
	//log.Printf("request_duration=%v", time.Since(start))
}

func putItem(w http.ResponseWriter, r *http.Request) {
	var item Item

	if err := json.NewDecoder(r.Body).Decode(&item); err != nil {
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}

	mu.Lock()
	defer mu.Unlock()

	store[item.Key] = item.Value

	fmt.Fprintf(
		auditFile,
		"PUT key=%s ts=%d\n",
		item.Key,
		time.Now().UnixNano(),
	)

	w.WriteHeader(http.StatusCreated)
}

func main() {
	var err error

	auditFile, err = os.OpenFile(
		"audit.log",
		os.O_APPEND|os.O_CREATE|os.O_WRONLY,
		0644,
	)

	if err != nil {
		panic(err)
	}

	// Enable useful runtime profiling.
	runtime.SetMutexProfileFraction(1)
	runtime.SetBlockProfileRate(1)

	go func() {
		log.Println(
			http.ListenAndServe("localhost:6060", nil),
		)
	}()

	http.HandleFunc("/item", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			getItem(w, r)

		case http.MethodPut:
			putItem(w, r)

		default:
			http.Error(
				w,
				"method not allowed",
				http.StatusMethodNotAllowed,
			)
		}
	})

	log.Println("server listening on :8080")

	log.Fatal(
		http.ListenAndServe(":8080", nil),
	)
}
