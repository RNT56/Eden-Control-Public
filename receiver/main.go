// Eden's optional HTTPS ingestion service. Management only exists on a
// private Unix socket, reachable by the operator's existing SSH transport.
package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"maps"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

const maximum = 16
const intakeLimit = 256 << 10

type obj = map[string]any

var hex32 = regexp.MustCompile("^[0-9a-f]{32}$")
var hex64 = regexp.MustCompile("^[0-9a-f]{64}$")

// Bound TLS handshakes as well as requests. Excess connections wait in the
// kernel queue without creating an unbounded number of Go handlers.
type intakeListener struct {
	net.Listener
	slots chan struct{}
}
type intakeConn struct {
	net.Conn
	once  sync.Once
	slots chan struct{}
}

func (l *intakeListener) Accept() (net.Conn, error) {
	l.slots <- struct{}{}
	c, err := l.Listener.Accept()
	if err != nil {
		<-l.slots
		return nil, err
	}
	return &intakeConn{Conn: c, slots: l.slots}, nil
}
func (c *intakeConn) Close() error {
	err := c.Conn.Close()
	c.once.Do(func() { <-c.slots })
	return err
}

func random(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}
func digest(s string) string { b := sha256.Sum256([]byte(s)); return hex.EncodeToString(b[:]) }
func replace(path string, value any) error {
	b, err := json.Marshal(value)
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(path), ".new-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(b); err == nil {
		err = f.Sync()
	}
	if e := f.Close(); err == nil {
		err = e
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

// The exact certificate is transferred over authenticated SSH, then pinned
// in the copied installer. No DNS, public CA, or machine-wide CA change.
type identity struct{ Cert, Key []byte }

func certificate(path, host string) (tls.Certificate, error) {
	var item identity
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		k, e := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
		if e != nil {
			return tls.Certificate{}, e
		}
		serial, e := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 127))
		if e != nil {
			return tls.Certificate{}, e
		}
		c := &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: "Eden Receiver"}, NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().AddDate(3, 0, 0), BasicConstraintsValid: true, IsCA: true, KeyUsage: x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
		if ip := net.ParseIP(host); ip != nil {
			c.IPAddresses = []net.IP{ip}
		} else {
			c.DNSNames = []string{host}
		}
		item.Cert, e = x509.CreateCertificate(rand.Reader, c, c, &k.PublicKey, k)
		if e != nil {
			return tls.Certificate{}, e
		}
		item.Key, e = x509.MarshalECPrivateKey(k)
		if e != nil {
			return tls.Certificate{}, e
		}
		if e = replace(path, item); e != nil {
			return tls.Certificate{}, e
		}
	} else if err != nil || json.Unmarshal(data, &item) != nil {
		return tls.Certificate{}, fmt.Errorf("private identity unavailable")
	}
	k, e := x509.ParseECPrivateKey(item.Key)
	if e != nil {
		return tls.Certificate{}, e
	}
	c, e := x509.ParseCertificate(item.Cert)
	if e != nil || c.VerifyHostname(host) != nil || time.Now().After(c.NotAfter) || !k.PublicKey.Equal(c.PublicKey) {
		return tls.Certificate{}, fmt.Errorf("bound identity mismatch or expired")
	}
	return tls.Certificate{Certificate: [][]byte{item.Cert}, PrivateKey: k, Leaf: c}, nil
}

type ticket struct {
	ID, Label, Vendor string
	Labels            bool
	Threats           bool
	Expires           int64
}
type device struct {
	ID, Label, Vendor string
	Labels            bool
	Threats           bool
	Digest            string
	At                int64
	Last, Previous    json.RawMessage
	Trend             []json.RawMessage
}
type frame struct {
	Schema    string          `json:"schema"`
	At        int64           `json:"at"`
	Clock     int64           `json:"clock_ns"`
	Labels    bool            `json:"labels_included"`
	System    json.RawMessage `json:"system"`
	Memory    json.RawMessage `json:"memory"`
	Disk      json.RawMessage `json:"disk"`
	Errors    []string        `json:"errors"`
	Truncated bool            `json:"truncated"`
}
type request struct {
	Action, ID, Label, Vendor string
	Labels                    bool
	After                     map[string]int64
	Observe                   bool
	Threats                   bool
	IDs                       []string
}

// Strictly numeric summaries have their own volatile path. They never enter
// the on-disk device, health history, or connection sample.
type signalFrame struct {
	At       int64     `json:"at"`
	Coverage []int     `json:"coverage"`
	Limited  bool      `json:"limited"`
	Buckets  [][]int64 `json:"buckets"`
}

func readSignals(raw []byte, now int64) (signalFrame, bool) {
	var f signalFrame
	reader := json.NewDecoder(bytes.NewReader(raw))
	reader.DisallowUnknownFields()
	if len(raw) > 2048 || reader.Decode(&f) != nil || reader.Decode(new(any)) != io.EOF || f.At%5 != 0 || f.At < now-25 || f.At > now+5 || len(f.Coverage) != 4 || f.Buckets == nil || len(f.Buckets) > 12 {
		return f, false
	}
	for _, code := range f.Coverage {
		if code < 0 || code > 3 {
			return f, false
		}
	}
	previous := f.At - 65
	for _, row := range f.Buckets {
		if len(row) != 8 || row[0] <= previous || row[0] >= f.At || row[0]%5 != 0 {
			return f, false
		}
		previous = row[0]
		for _, n := range row[1:] {
			if n < 0 || n > 2048 {
				return f, false
			}
		}
	}
	return f, true
}

type relay struct {
	sync.Mutex
	dir, cert string
	code      []byte
	devices   map[string]device
	pending   map[string]ticket
	flows     map[string]json.RawMessage
	polls     map[string]int64
	wanted    map[string]int64
	signals   map[string]signalFrame
	round     string
	started   int64
}

func (s *relay) path(id string) string { return filepath.Join(s.dir, "node-"+id+".json") }
func (s *relay) load() error {
	paths, e := filepath.Glob(filepath.Join(s.dir, "node-*.json"))
	if e != nil {
		return e
	}
	if len(paths) > maximum {
		return fmt.Errorf("invalid storage")
	}
	for _, p := range paths {
		var d device
		b, e := os.ReadFile(p)
		if e != nil || json.Unmarshal(b, &d) != nil || !hex32.MatchString(d.ID) || p != s.path(d.ID) || !hex64.MatchString(d.Digest) {
			return fmt.Errorf("invalid observation record")
		}
		s.devices[d.Digest] = d
	}
	return nil
}
func (s *relay) prune(now int64) {
	for id, until := range s.wanted {
		if until <= now {
			delete(s.wanted, id)
			delete(s.signals, id)
		}
	}
	for id, f := range s.signals {
		if f.At < now-30 {
			delete(s.signals, id)
		}
	}
	for k, p := range s.pending {
		if p.Expires <= now {
			delete(s.pending, k)
		}
	}
	if s.round != "" && now-s.started >= 45 {
		s.round = ""
		s.started = 0
		clear(s.flows)
	}
}

// Drop unclaimed invitations and transient connection observations even
// after the last viewer and device have gone offline.
func (s *relay) expire(done <-chan struct{}) {
	tick := time.NewTicker(5 * time.Second)
	defer tick.Stop()
	for {
		select {
		case <-done:
			return
		case now := <-tick.C:
			s.Lock()
			s.prune(now.Unix())
			s.Unlock()
		}
	}
}
func (s *relay) admin(q request) obj {
	s.Lock()
	defer s.Unlock()
	now := time.Now().Unix()
	s.prune(now)
	switch q.Action {
	case "signals":
		if len(q.IDs) > maximum {
			return obj{"error": "limit"}
		}
		if s.signals == nil {
			s.signals = map[string]signalFrame{}
		}
		s.wanted = map[string]int64{}
		for _, d := range s.devices {
			if !d.Threats {
				continue
			}
			for _, id := range q.IDs {
				if d.ID == id {
					s.wanted[id] = now + 20
				}
			}
		}
		for id := range s.signals {
			if s.wanted[id] == 0 {
				delete(s.signals, id)
			}
		}
		return obj{"frames": maps.Clone(s.signals)}
	case "status":
		return obj{"ok": true, "devices": len(s.devices), "pending": len(s.pending), "bundle": digest(string(s.code)), "certificate": digest(s.cert)}
	case "invite":
		if len(s.devices)+len(s.pending) >= maximum || len(q.Label) > 192 || len(q.Vendor) > 24 {
			return obj{"error": "limit"}
		}
		key := random(32)
		p := ticket{random(16), q.Label, q.Vendor, q.Labels, q.Threats, now + 600}
		s.pending[digest(key)] = p
		return obj{"id": p.ID, "invite": key, "expires": p.Expires, "ca": s.cert, "bundle": digest(string(s.code))}
	case "cancel":
		for k, p := range s.pending {
			if p.ID == q.ID {
				delete(s.pending, k)
				return obj{"ok": true}
			}
		}
	case "revoke":
		for k, d := range s.devices {
			if d.ID == q.ID {
				if os.Remove(s.path(d.ID)) != nil {
					return obj{"error": "storage"}
				}
				delete(s.devices, k)
				delete(s.flows, d.ID)
				delete(s.polls, d.ID)
				delete(s.wanted, d.ID)
				delete(s.signals, d.ID)
				return obj{"ok": true}
			}
		}
	case "sync":
		list := []obj{}
		invites := []string{}
		for _, p := range s.pending {
			invites = append(invites, p.ID)
		}
		for _, d := range s.devices {
			v := obj{"id": d.ID, "label": d.Label, "vendor": d.Vendor, "labels": d.Labels, "threats": d.Threats, "at": d.At}
			if q.After[d.ID] != d.At {
				v["last"] = d.Last
				v["previous"] = d.Previous
				v["trend"] = d.Trend
			}
			list = append(list, v)
		}
		out := obj{"devices": list, "pending": invites, "certificate": digest(s.cert)}
		if q.Observe && len(s.devices) > 0 {
			if s.started > 0 && now >= s.started && now-s.started < 42 {
				out["key"] = s.round
				out["flows"] = maps.Clone(s.flows)
				out["at"] = s.started
			}
			if now-s.started >= 14 {
				s.started = now
				s.round = random(32)
				s.flows = make(map[string]json.RawMessage)
			}
		}
		return out
	}
	return obj{"error": "unknown"}
}

func (s *relay) record(d device, data json.RawMessage, now int64) bool {
	var f frame
	if len(data) > intakeLimit || json.Unmarshal(data, &f) != nil || f.Schema != "eden.discovery/v1" || f.At > now+30 || now-f.At > 180 || f.At <= d.At || f.Labels != d.Labels || f.Clock < 0 || len(f.Errors) > 64 {
		return false
	}
	if d.At > 0 && f.At-d.At < 60 {
		return false
	}
	point, e := json.Marshal(f)
	if e != nil || len(point) > 4096 {
		return false
	}
	d.Trend = append(d.Trend, point)
	if len(d.Trend) > 577 {
		d.Trend = d.Trend[1:]
	}
	d.At = f.At
	d.Previous = d.Last
	d.Last = data
	if replace(s.path(d.ID), d) != nil {
		return false
	}
	s.devices[d.Digest] = d
	return true
}

func (s *relay) ingest(path, auth string, b []byte, now int64) (any, int) {
	s.Lock()
	defer s.Unlock()
	s.prune(now)
	token := digest(auth)
	if p, ok := s.pending[token]; ok {
		switch path {
		case "/v1/package":
			return s.code, 200
		case "/v1/join":
			var in struct {
				Digest   string
				Snapshot json.RawMessage
			}
			if json.Unmarshal(b, &in) != nil || !hex64.MatchString(in.Digest) || in.Digest == token {
				return nil, 400
			}
			if _, exists := s.devices[in.Digest]; exists {
				return nil, 409
			}
			name := p.Label
			if name == "" {
				name = "Server " + p.ID[:5]
			}
			for _, d := range s.devices {
				if d.Label == name {
					name += " · " + p.ID[:5]
					break
				}
			}
			d := device{ID: p.ID, Label: name, Vendor: p.Vendor, Labels: p.Labels, Threats: p.Threats, Digest: in.Digest}
			if !s.record(d, in.Snapshot, now) {
				return nil, 422
			}
			delete(s.pending, token)
			return obj{"ok": true, "id": p.ID}, 200
		}
	}
	d, ok := s.devices[token]
	if !ok {
		return nil, 403
	}
	switch path {
	case "/v1/report":
		if !s.record(d, b, now) {
			return nil, 422
		}
	case "/v1/signals":
		if !d.Threats || s.wanted[d.ID] <= now {
			return nil, 422
		}
		f, valid := readSignals(b, now)
		if !valid || s.signals[d.ID].At >= f.At {
			return nil, 422
		}
		s.signals[d.ID] = f
	case "/v1/pulse":
		if now-s.polls[d.ID] < 4 {
			return nil, 429
		}
		s.polls[d.ID] = now
		reply := obj{"ok": true}
		if d.Threats && s.wanted[d.ID] > now {
			reply["signals"] = true
		}
		if now >= s.started && now-s.started < 25 && s.flows[d.ID] == nil {
			reply["round"] = s.round
		}
		return reply, 200
	case "/v1/flow":
		var in struct {
			Round  string
			Report json.RawMessage
		}
		if json.Unmarshal(b, &in) != nil || s.round == "" || in.Round != s.round || now < s.started || now-s.started >= 30 || s.flows[d.ID] != nil || len(in.Report) == 0 || len(in.Report) > intakeLimit {
			return nil, 422
		}
		s.flows[d.ID] = in.Report
	default:
		return nil, 404
	}
	return obj{"ok": true}, 200
}

func (s *relay) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Connection", "close")
	auth := r.Header.Get("Authorization")
	if r.Method != "POST" || r.URL.RawQuery != "" || r.ContentLength < 0 || r.ContentLength > intakeLimit+1024 || !strings.HasPrefix(auth, "Bearer ") || !hex64.MatchString(auth[7:]) {
		w.WriteHeader(403)
		return
	}
	// Reject unauthenticated requests before reading the body.
	k := digest(auth[7:])
	s.Lock()
	_, deviceOK := s.devices[k]
	invite, invited := s.pending[k]
	s.Unlock()
	if !deviceOK && (!invited || invite.Expires <= time.Now().Unix()) {
		w.WriteHeader(403)
		return
	}
	if r.Context().Err() != nil {
		w.WriteHeader(http.StatusRequestTimeout)
		return
	}
	b, err := io.ReadAll(http.MaxBytesReader(w, r.Body, intakeLimit+1024))
	if r.Context().Err() != nil {
		w.WriteHeader(http.StatusRequestTimeout)
		return
	}
	if err != nil {
		w.WriteHeader(400)
		return
	}
	out, status := s.ingest(r.URL.Path, auth[7:], b, time.Now().Unix())
	if payload, ok := out.([]byte); ok {
		w.Header().Set("Content-Type", "application/octet-stream")
		w.Write(payload)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if status == 200 {
		json.NewEncoder(w).Encode(out)
	}
}

func (s *relay) private(l net.Listener) {
	for {
		c, e := l.Accept()
		if e != nil {
			return
		}
		c.SetDeadline(time.Now().Add(10 * time.Second))
		var q request
		if json.NewDecoder(io.LimitReader(c, 16384)).Decode(&q) == nil {
			json.NewEncoder(c).Encode(s.admin(q))
		}
		c.Close()
	}
}
func run() error {
	if len(os.Args) < 3 {
		return fmt.Errorf("use serve or admin with a private state directory")
	}
	dir := os.Args[2]
	sock := filepath.Join(dir, "operator.sock")
	if os.Args[1] == "admin" {
		c, e := net.DialTimeout("unix", sock, 3*time.Second)
		if e != nil {
			return e
		}
		defer c.Close()
		c.SetDeadline(time.Now().Add(15 * time.Second))
		var q request
		if e = json.NewDecoder(io.LimitReader(os.Stdin, 16384)).Decode(&q); e != nil {
			return e
		}
		if e = json.NewEncoder(c).Encode(q); e != nil {
			return e
		}
		_, e = io.Copy(os.Stdout, io.LimitReader(c, 64<<20))
		return e
	}
	if os.Args[1] != "serve" || len(os.Args) != 6 {
		return fmt.Errorf("serve STATE HOST ADDRESS PACKAGE")
	}
	info, e := os.Lstat(dir)
	if e != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return fmt.Errorf("private directory required")
	}
	cert, e := certificate(filepath.Join(dir, "identity.json"), os.Args[3])
	if e != nil {
		return e
	}
	code, e := os.ReadFile(os.Args[5])
	if e != nil || len(code) == 0 || len(code) > 512000 {
		return fmt.Errorf("observer bundle unavailable")
	}
	s := &relay{dir: dir, cert: base64.StdEncoding.EncodeToString(cert.Certificate[0]), code: code, devices: map[string]device{}, pending: map[string]ticket{}, flows: map[string]json.RawMessage{}, polls: map[string]int64{}}
	if e = s.load(); e != nil {
		return e
	}
	public, e := net.Listen("tcp", os.Args[4])
	if e != nil {
		return e
	}
	defer public.Close()
	if old, err := os.Lstat(sock); err == nil && old.Mode()&os.ModeSocket != 0 {
		os.Remove(sock)
	}
	local, e := net.Listen("unix", sock)
	if e != nil {
		return e
	}
	defer local.Close()
	if e = os.Chmod(sock, 0600); e != nil {
		return e
	}
	go s.private(local)
	done := make(chan struct{})
	defer close(done)
	go s.expire(done)
	config := &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS13, NextProtos: []string{"http/1.1"}}
	srv := &http.Server{Handler: s, ReadTimeout: 8 * time.Second, ReadHeaderTimeout: 5 * time.Second, WriteTimeout: 12 * time.Second, MaxHeaderBytes: 4096, ErrorLog: log.New(io.Discard, "", 0)}
	return srv.Serve(tls.NewListener(&intakeListener{Listener: public, slots: make(chan struct{}, 48)}, config))
}
func main() {
	if run() != nil {
		fmt.Fprintln(os.Stderr, "Eden receiver unavailable. Check configuration and private state.")
		os.Exit(1)
	}
}
