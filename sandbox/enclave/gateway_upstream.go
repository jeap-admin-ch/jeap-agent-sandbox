package mitm

import (
	"bufio"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

type jeapRouteConfig struct {
	NativePolicy bool
	Proxy        string
	Direct       []string
	Allowed      []string
}

var jeapRoutes jeapRouteConfig
var jeapRoutesOnce sync.Once

func jeapGatewayConfig() jeapRouteConfig {
	jeapRoutesOnce.Do(func() {
		path := os.Getenv("JEAP_GATEWAY_ROUTES")
		if path == "" {
			return
		}
		data, err := os.ReadFile(path)
		if err != nil {
			panic("cannot read gateway routes")
		}
		if json.Unmarshal(data, &jeapRoutes) != nil {
			panic("invalid gateway routes")
		}
		// Credentials stay out of the world-readable routes file.
		if userinfo := os.Getenv("JEAP_GATEWAY_PROXY_USERINFO"); userinfo != "" && jeapRoutes.Proxy != "" {
			proxy, err := url.Parse(jeapRoutes.Proxy)
			if err != nil {
				panic("invalid gateway proxy")
			}
			credentials, err := url.Parse("http://" + userinfo + "@proxy")
			if err != nil || credentials.User == nil {
				panic("invalid gateway proxy credentials")
			}
			proxy.User = credentials.User
			jeapRoutes.Proxy = proxy.String()
		}
	})
	return jeapRoutes
}

// jeapHostPermitted applies the explicit route allowlist unless Enclave's native policy enforces it.
func jeapHostPermitted(host string) bool {
	config := jeapGatewayConfig()
	if config.Proxy == "" || config.NativePolicy {
		return true
	}
	for _, item := range config.Allowed {
		if strings.EqualFold(item, host) {
			return true
		}
	}
	return false
}

// jeapRejectPlainHTTP refuses cleartext requests when traffic is routed upstream.
func jeapRejectPlainHTTP(w http.ResponseWriter, scheme string) bool {
	if jeapGatewayConfig().Proxy == "" || scheme == "https" {
		return false
	}
	http.Error(w, "HTTPS required", http.StatusForbidden)
	return true
}

func jeapGatewayProxy(req *http.Request) (*url.URL, error) {
	config := jeapGatewayConfig()
	if config.Proxy == "" {
		return nil, nil
	}
	if req.URL.Scheme != "https" || (req.URL.Port() != "" && req.URL.Port() != "443") {
		return nil, fmt.Errorf("gateway routes require HTTPS port 443")
	}
	host := strings.ToLower(req.URL.Hostname())
	allowed := config.NativePolicy && hostAllowed(host, config.Allowed)
	for _, item := range config.Allowed {
		if item == host {
			allowed = true
		}
	}
	if !allowed {
		return nil, fmt.Errorf("host outside gateway allowlist")
	}
	for _, item := range config.Direct {
		if item == host {
			return nil, nil
		}
	}
	return url.Parse(config.Proxy)
}
func jeapGatewayDial(address string) (net.Conn, error) {
	target := &http.Request{URL: &url.URL{Scheme: "https", Host: address}}
	proxy, err := jeapGatewayProxy(target)
	if err != nil {
		return nil, err
	}
	dialer := net.Dialer{Timeout: 10 * time.Second}
	if proxy == nil {
		return dialer.Dial("tcp", address)
	}
	if proxy.Scheme != "http" {
		return nil, fmt.Errorf("only HTTP CONNECT upstream proxies supported")
	}
	endpoint := proxy.Host
	if proxy.Port() == "" {
		endpoint = net.JoinHostPort(proxy.Hostname(), "80")
	}
	conn, err := dialer.Dial("tcp", endpoint)
	if err != nil {
		return nil, err
	}
	conn.SetDeadline(time.Now().Add(15 * time.Second))
	req := &http.Request{Method: "CONNECT", URL: &url.URL{Opaque: address}, Host: address, Header: make(http.Header)}
	if proxy.User != nil {
		password, _ := proxy.User.Password()
		req.Header.Set("Proxy-Authorization", "Basic "+base64.StdEncoding.EncodeToString([]byte(proxy.User.Username()+":"+password)))
	}
	if err = req.Write(conn); err != nil {
		conn.Close()
		return nil, err
	}
	reader := bufio.NewReader(conn)
	response, err := http.ReadResponse(reader, req)
	if err != nil {
		conn.Close()
		return nil, err
	}
	if response.StatusCode != 200 {
		conn.Close()
		return nil, fmt.Errorf("upstream CONNECT returned %d", response.StatusCode)
	}
	conn.SetDeadline(time.Time{})
	return &jeapBufferedConn{Conn: conn, reader: reader}, nil
}

type jeapBufferedConn struct {
	net.Conn
	reader *bufio.Reader
}

func (c *jeapBufferedConn) Read(p []byte) (int, error) { return c.reader.Read(p) }
func jeapGatewayDialLocalAware(address string) (net.Conn, error) {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		return nil, err
	}
	if ip := net.ParseIP(host); ip != nil && ip.IsLoopback() {
		return (&net.Dialer{Timeout: 10 * time.Second}).Dial("tcp", address)
	}
	return jeapGatewayDial(address)
}
