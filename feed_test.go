package gotiktoklive

import (
	"io"
	"net/http"
	"net/http/cookiejar"
	"sort"
	"strings"
	"testing"

	"github.com/Davincible/gotiktoklive/tests"
)

type feedRoundTripper func(*http.Request) (*http.Response, error)

func (f feedRoundTripper) RoundTrip(req *http.Request) (*http.Response, error) {
	return f(req)
}

func TestFeedNextPaginatesAndAccumulatesUniqueStreams(t *testing.T) {
	responses := []string{
		`{"status_code":0,"extra":{"has_more":true,"max_time":100},"data":[{"rid":"impression-1","data":{"id_str":"room-1","user_count":100}}]}`,
		`{"status_code":0,"extra":{"has_more":false,"max_time":50},"data":[{"rid":"impression-2","data":{"id_str":"room-1","user_count":200}},{"rid":"impression-3","data":{"id_str":"room-2","user_count":50}}]}`,
	}
	requests := 0
	client := &http.Client{Transport: feedRoundTripper(func(req *http.Request) (*http.Response, error) {
		query := req.URL.Query()
		if query.Get("channel_id") != "87" || query.Get("req_from") != "live_mt_pc_web_rec_tab_refresh" {
			t.Errorf("unexpected feed query: %v", query)
		}
		if requests > 0 && query.Get("max_time") != "100" {
			t.Errorf("second page used max_time %q, want 100", query.Get("max_time"))
		}
		body := responses[requests]
		requests++
		return &http.Response{
			StatusCode: http.StatusOK,
			Header:     make(http.Header),
			Body:       io.NopCloser(strings.NewReader(body)),
			Request:    req,
		}, nil
	})}
	tiktok := &TikTok{c: client}
	feed := tiktok.NewFeed()

	for feed.HasMore {
		if _, err := feed.Next(); err != nil {
			t.Fatal(err)
		}
	}
	if requests != 2 {
		t.Fatalf("made %d requests, want 2", requests)
	}
	if len(feed.LiveStreams) != 2 {
		t.Fatalf("got %d unique streams, want 2", len(feed.LiveStreams))
	}
	if got := feed.LiveStreams[1].Room.IDStr; got != "room-2" {
		t.Fatalf("second stream room ID = %q, want room-2", got)
	}
	if got := feed.LiveStreams[0].Room.UserCount; got != 200 {
		t.Fatalf("duplicate room's viewer count = %d, want latest count 200", got)
	}
}

func TestLiveStreamTrackUsesRoomID(t *testing.T) {
	stream := &LiveStream{
		Rid:  "feed-impression-id",
		Room: &RoomInfo{IDStr: "actual-room-id"},
	}
	if got := stream.roomID(); got != "actual-room-id" {
		t.Fatalf("roomID() = %q, want actual-room-id", got)
	}
}

func TestFeedNextReportsAPIErrorPayload(t *testing.T) {
	client := &http.Client{Transport: feedRoundTripper(func(req *http.Request) (*http.Response, error) {
		return &http.Response{
			StatusCode: http.StatusOK,
			Header:     make(http.Header),
			Body:       io.NopCloser(strings.NewReader(`{"status_code":10011,"data":{"message":"Request params error"}}`)),
			Request:    req,
		}, nil
	})}
	feed := (&TikTok{c: client}).NewFeed()
	_, err := feed.Next()
	if err == nil || !strings.Contains(err.Error(), "Request params error") {
		t.Fatalf("got error %v, want TikTok's request-parameter error", err)
	}
}

func TestSetFeedCookiesSendsCookiesToFeed(t *testing.T) {
	jar, err := cookiejar.New(nil)
	if err != nil {
		t.Fatal(err)
	}
	client := &http.Client{Jar: jar, Transport: feedRoundTripper(func(req *http.Request) (*http.Response, error) {
		cookie, err := req.Cookie("fixture_session")
		if err != nil || cookie.Value != "fixture-value" {
			t.Errorf("feed request did not include the configured cookie")
		}
		return &http.Response{
			StatusCode: http.StatusOK,
			Header:     make(http.Header),
			Body:       io.NopCloser(strings.NewReader(`{"status_code":0,"extra":{"has_more":false},"data":[]}`)),
			Request:    req,
		}, nil
	})}
	tiktok := &TikTok{c: client}
	if err := tiktok.SetFeedCookies([]*http.Cookie{{
		Name: "fixture_session", Value: "fixture-value", Domain: ".tiktok.com", Path: "/", Secure: true,
	}}); err != nil {
		t.Fatal(err)
	}
	if _, err := tiktok.NewFeed().Next(); err != nil {
		t.Fatal(err)
	}
}

func TestFeedItem(t *testing.T) {
	tiktok := NewTikTok()
	feed := tiktok.NewFeed()

	items := []*LiveStream{}
	i := 0
	for {
		feedItem, err := feed.Next()
		if err != nil {
			t.Fatal(err)
		}
		items = append(items, feedItem.LiveStreams...)
		i++
		t.Logf("%d : %d, %v", feedItem.Extra.MaxTime, len(feedItem.LiveStreams), feedItem.Extra.HasMore)
		for _, stream := range feedItem.LiveStreams {
			t.Logf("%s : %d viewers, %s", stream.Room.Owner.Nickname, stream.Room.UserCount, stream.LiveReason)
		}

		if !feedItem.Extra.HasMore || i > 5 {
			break
		}
	}
	t.Logf("Found %d items, over %d requests", len(items), i)

	sort.Slice(items, func(i, j int) bool {
		return items[i].Room.UserCount > items[j].Room.UserCount
	})

	tests.USERNAME = items[0].Room.Owner.Username
	t.Logf("Setting username to %s", items[0].Room.Owner.Username)
}
