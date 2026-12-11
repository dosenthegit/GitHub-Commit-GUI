package job

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"time"
)

var tokenPattern = regexp.MustCompile(`^[a-f0-9]{64}$`)

// Client implements the job protocol over HTTPS. The host supplies a transport
// configured with the required trust roots and, when needed, a client certificate.
type Client struct {
	origin *url.URL
	token  string
	http   *http.Client
}

func NewClient(origin, token string, transport http.RoundTripper) (*Client, error) {
	address, err := url.Parse(origin)
	if err != nil || address.Scheme != "https" || address.Hostname() == "" || address.User != nil ||
		(address.Path != "" && address.Path != "/") || address.RawQuery != "" ||
		address.ForceQuery || address.Fragment != "" || !tokenPattern.MatchString(token) {
		return nil, errors.New("invalid agent HTTPS origin or credential")
	}
	return &Client{
		origin: address, token: token,
		http: &http.Client{Transport: transport, Timeout: 30 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
	}, nil
}

func (c *Client) Claim(ctx context.Context, offer Offer) (bool, error) {
	var reply struct {
		Accepted *bool `json:"accepted"`
	}
	payload := map[string]any{"claim": map[string]string{"id": offer.ID, "reservation": offer.Reservation}}
	if err := c.post(ctx, "poll", payload, &reply); err != nil {
		return false, err
	}
	if reply.Accepted == nil {
		return false, errors.New("server did not confirm the reservation")
	}
	return *reply.Accepted, nil
}

func (c *Client) Report(ctx context.Context, result Result) error {
	var reply struct {
		OK bool `json:"ok"`
	}
	if err := c.post(ctx, "report", result, &reply); err != nil {
		return err
	}
	if !reply.OK {
		return errors.New("server did not accept the result")
	}
	return nil
}

func (c *Client) post(ctx context.Context, operation string, payload, reply any) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	endpoint := c.origin.ResolveReference(&url.URL{Path: "/api/runner/" + operation})
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint.String(), bytes.NewReader(body))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Authorization", "Bearer "+c.token)
	response, err := c.http.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("Patchplan %s returned HTTP %d", operation, response.StatusCode)
	}
	const limit = 64 * 1024
	data, err := io.ReadAll(io.LimitReader(response.Body, limit+1))
	if err != nil {
		return err
	}
	if len(data) > limit {
		return errors.New("agent response exceeded the size limit")
	}
	return json.Unmarshal(data, reply)
}
