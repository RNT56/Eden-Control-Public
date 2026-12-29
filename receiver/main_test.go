package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync"
	"testing"
	"time"
)

func testReceiver(t *testing.T) *relay {
	return &relay{dir: t.TempDir(), code: []byte("dummy"), devices: map[string]device{}, pending: map[string]ticket{}, flows: map[string]json.RawMessage{}, polls: map[string]int64{}}
}

// The same observations are replayed through the Python projection in test_receiver.py.
func TestObservationContract(t *testing.T) {
	raw, err := os.ReadFile("testdata/observations.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Name     string
		Now      int64
		Snapshot json.RawMessage
		Ingest   bool
	}
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) < 6 {
		t.Fatal("invalid observation fixture", err)
	}
	for _, c := range cases {
		t.Run(c.Name, func(t *testing.T) {
			s := testReceiver(t)
			d := device{ID: strings.Repeat("a", 32), Digest: strings.Repeat("b", 64)}
			if s.record(d, c.Snapshot, c.Now) != c.Ingest {
				t.Fatal("unexpected intake decision")
			}
			if (len(s.devices) > 0) != c.Ingest {
				t.Fatal("state and decision differ")
			}
		})
	}
}

func TestExpiryAndCapacity(t *testing.T) {
	s := testReceiver(t)
	var invite obj
	for range maximum {
		invite = s.admin(request{Action: "invite"})
		if invite["id"] == nil {
			t.Fatal("unexpected refusal")
		}
	}
	if s.admin(request{Action: "invite"})["error"] != "limit" {
		t.Fatal("expected capacity limit")
	}
	if _, code := s.ingest("/v1/package", invite["invite"].(string), nil, invite["expires"].(int64)); code != 403 {
		t.Fatal("expired invite accepted")
	}
	if s.admin(request{Action: "invite"})["id"] == nil {
		t.Fatal("slot was not reclaimed")
	}
}

func TestObservationScopeAndTiming(t *testing.T) {
	s := testReceiver(t)
	q := s.admin(request{Action: "invite", Label: "Sample node"})
	now := time.Now().Unix()
	key := strings.Repeat("a", 64)
	join := func(labelScope bool, at int64) int {
		payload := fmt.Sprintf("{\"digest\":%q,\"snapshot\":{\"schema\":\"eden.discovery/v1\",\"at\":%d,\"labels_included\":%t}}", digest(key), at, labelScope)
		_, code := s.ingest("/v1/join", q["invite"].(string), []byte(payload), now)
		return code
	}
	if join(true, now) != 422 || join(false, now-181) != 422 || join(false, now+31) != 422 || len(s.devices) != 0 {
		t.Fatal("invalid observation accepted")
	}
	if join(false, now) != 200 || join(false, now) != 403 {
		t.Fatal("expected one successful claim")
	}
	if _, code := s.ingest("/v1/pulse", key, nil, now); code != 200 {
		t.Fatal("first pulse")
	}
	if _, code := s.ingest("/v1/pulse", key, nil, now+1); code != 429 {
		t.Fatal("pulse throttling")
	}
	s.admin(request{Action: "sync", Observe: true})
	payload := []byte(fmt.Sprintf("{\"round\":%q,\"report\":{}}", s.round))
	if _, code := s.ingest("/v1/flow", key, payload, s.started+1); code != 200 {
		t.Fatal("flow refused")
	}
	if _, code := s.ingest("/v1/flow", key, payload, s.started+2); code != 422 {
		t.Fatal("duplicate flow")
	}
}

func TestConnectionSlotIsReturnedOnce(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	slots := make(chan struct{}, 2)
	slots <- struct{}{}
	slots <- struct{}{}
	c := &intakeConn{Conn: a, slots: slots}
	c.Close()
	c.Close()
	if len(slots) != 1 {
		t.Fatal("slot count")
	}
}

type cancelAfterRead struct {
	io.Reader
	cancel context.CancelFunc
}

func (r cancelAfterRead) Read(b []byte) (int, error) {
	n, err := r.Reader.Read(b)
	r.cancel()
	return n, err
}

func TestCancelledHTTPJoinLeavesInviteAvailable(t *testing.T) {
	service := testReceiver(t)
	invite := service.admin(request{Action: "invite"})["invite"].(string)
	payload := fmt.Sprintf(`{"digest":%q,"snapshot":{"schema":"eden.discovery/v1","at":%d,"labels_included":false}}`, digest(strings.Repeat("c", 64)), time.Now().Unix())
	for _, phase := range []string{"before", "reading", "retry"} {
		req := httptest.NewRequest(http.MethodPost, "/v1/join", strings.NewReader(payload))
		req.Header.Set("Authorization", "Bearer "+invite)
		ctx, cancel := context.WithCancel(req.Context())
		if phase == "before" {
			cancel()
		}
		if phase == "reading" {
			req.Body = io.NopCloser(cancelAfterRead{req.Body, cancel})
		}
		out := httptest.NewRecorder()
		service.ServeHTTP(out, req.WithContext(ctx))
		cancel()
		if phase == "retry" {
			if out.Code != 200 || len(service.devices) != 1 {
				t.Fatal("cancelled claim consumed the invitation")
			}
		} else if out.Code != http.StatusRequestTimeout || len(service.devices) != 0 {
			t.Fatalf("join committed after cancellation %s", phase)
		}
	}
}

func TestHTTPObservationRestartAndConcurrentReaders(t *testing.T) {
	service := testReceiver(t)
	post := func(s *relay, path, token, body string) *httptest.ResponseRecorder {
		recorder := httptest.NewRecorder()
		request := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
		request.Header.Set("Authorization", "Bearer "+token)
		s.ServeHTTP(recorder, request)
		return recorder
	}
	ticket := service.admin(request{Action: "invite", Label: "Sample node"})
	invite := ticket["invite"].(string)
	bundle := post(service, "/v1/package", invite, "")
	if bundle.Code != 200 || bundle.Body.String() != "dummy" || bundle.Header().Get("Cache-Control") != "no-store" {
		t.Fatal("package response differs from the observer contract")
	}
	key := strings.Repeat("b", 64)
	now := time.Now().Unix()
	observation := func(at int64) string {
		return fmt.Sprintf(`{"schema":"eden.discovery/v1","at":%d,"labels_included":false}`, at)
	}
	joined := post(service, "/v1/join", invite, fmt.Sprintf(`{"digest":%q,"snapshot":%s}`, digest(key), observation(now-90)))
	if joined.Code != 200 {
		t.Fatal("join failed", joined.Code)
	}
	restart := testReceiver(t)
	restart.dir = service.dir
	if err := restart.load(); err != nil {
		t.Fatal(err)
	}
	var group sync.WaitGroup
	for range 24 {
		group.Add(1)
		go func() {
			defer group.Done()
			if restart.admin(request{Action: "status"})["devices"] != 1 {
				t.Error("lost observer")
			}
			restart.admin(request{Action: "sync"})
		}()
	}
	report := post(restart, "/v1/report", key, observation(now))
	group.Wait()
	if report.Code != 200 || restart.devices[digest(key)].At != now {
		t.Fatal("observation missing")
	}
	if post(restart, "/v1/report", key, observation(now)).Code != 422 {
		t.Fatal("accepted duplicate sample")
	}
	if post(restart, "/v1/pulse", key, "").Code != 200 {
		t.Fatal("pulse missing")
	}
	if restart.admin(request{Action: "revoke", ID: ticket["id"].(string)})["ok"] != true {
		t.Fatal("revoke failed")
	}
	after := testReceiver(t)
	after.dir = service.dir
	if err := after.load(); err != nil || len(after.devices) > 0 {
		t.Fatal("revocation not durable", err)
	}
}
