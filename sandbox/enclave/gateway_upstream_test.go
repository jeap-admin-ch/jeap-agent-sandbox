package mitm

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"sync"
	"testing"
)

func TestGatewayProxyRouting(t *testing.T) {
	jeapRoutesOnce.Do(func() {})
	jeapRoutes = jeapRouteConfig{Proxy: "http://127.0.0.1:8080", Direct: []string{"internal.example"}, Allowed: []string{"external.example", "internal.example"}}
	defer func() { jeapRoutes = jeapRouteConfig{}; jeapRoutesOnce = sync.Once{} }()
	for _, test := range []struct {
		host          string
		proxy, denied bool
	}{
		{"external.example", true, false}, {"internal.example", false, false}, {"sub.external.example", false, true},
	} {
		req := &http.Request{URL: &url.URL{Scheme: "https", Host: test.host}}
		proxy, err := jeapGatewayProxy(req)
		if (err != nil) != test.denied || (proxy != nil) != test.proxy {
			t.Fatalf("unexpected route for %s", test.host)
		}
	}
}
func TestGatewayConnectTunnel(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "CONNECT" || r.Host != "external.example:443" {
			t.Errorf("unexpected CONNECT target")
		}
		conn, buffer, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		defer conn.Close()
		buffer.WriteString("HTTP/1.1 200 Connection established\r\n\r\n")
		buffer.Flush()
		io.Copy(conn, conn)
	}))
	defer server.Close()
	jeapRoutesOnce.Do(func() {})
	jeapRoutes = jeapRouteConfig{Proxy: server.URL, Allowed: []string{"external.example"}}
	defer func() { jeapRoutes = jeapRouteConfig{}; jeapRoutesOnce = sync.Once{} }()
	conn, err := jeapGatewayDial("external.example:443")
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.Write([]byte("hello"))
	data := make([]byte, 5)
	if _, err = io.ReadFull(conn, data); err != nil || strings.TrimSpace(string(data)) != "hello" {
		t.Fatal("tunnel failed", err)
	}
}

func TestGatewayProxyCredentialsComeFromEnvironment(t *testing.T) {
	routes := t.TempDir() + "/routes.json"
	if err := os.WriteFile(routes, []byte(`{"Proxy":"http://10.0.0.1:3128","Allowed":["external.example"]}`), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("JEAP_GATEWAY_ROUTES", routes)
	t.Setenv("JEAP_GATEWAY_PROXY_USERINFO", "user%40example:p%3Ass")
	jeapRoutes, jeapRoutesOnce = jeapRouteConfig{}, sync.Once{}
	defer func() { jeapRoutes = jeapRouteConfig{}; jeapRoutesOnce = sync.Once{} }()
	proxy, err := jeapGatewayProxy(&http.Request{URL: &url.URL{Scheme: "https", Host: "external.example"}})
	if err != nil || proxy == nil || proxy.Host != "10.0.0.1:3128" {
		t.Fatalf("unexpected proxy %v: %v", proxy, err)
	}
	password, _ := proxy.User.Password()
	if proxy.User.Username() != "user@example" || password != "p:ss" {
		t.Fatalf("unexpected credentials %v", proxy.User)
	}
}

func TestGatewayPatchedChecks(t *testing.T) {
	jeapRoutesOnce.Do(func() {})
	jeapRoutes = jeapRouteConfig{Proxy: "http://127.0.0.1:8080", Allowed: []string{"external.example"}}
	defer func() { jeapRoutes = jeapRouteConfig{}; jeapRoutesOnce = sync.Once{} }()
	if !jeapHostPermitted("External.example") || jeapHostPermitted("other.example") {
		t.Fatal("unexpected allowlist decision")
	}
	recorder := httptest.NewRecorder()
	if !jeapRejectPlainHTTP(recorder, "http") || recorder.Code != http.StatusForbidden || jeapRejectPlainHTTP(recorder, "https") {
		t.Fatal("plain HTTP must be rejected when routing upstream")
	}
	jeapRoutes.NativePolicy = true
	if !jeapHostPermitted("other.example") {
		t.Fatal("native policy owns the allowlist")
	}
}
