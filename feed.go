package gotiktoklive

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strconv"
)

// Feed allows you to fetch reccomended livestreams.
type Feed struct {
	t *TikTok

	// All collected reccomended livestreams
	LiveStreams []*LiveStream

	HasMore bool
	maxTime int64
	seen    map[string]int
	cursors map[int64]struct{}
}

// NewFeed creates a new Feed instance. Start fetching reccomended livestreams
//
//	with Feed.Next().
func (t *TikTok) NewFeed() *Feed {
	return &Feed{
		t:           t,
		LiveStreams: []*LiveStream{},
		HasMore:     true,
		seen:        make(map[string]int),
		cursors:     make(map[int64]struct{}),
	}
}

// Next fetches the next couple of recommended live streams, if available.
// You can call this as long as Feed.HasMore = true. All items will be added
//
//	to the Feed.LiveStreams list.
func (f *Feed) Next() (*FeedItem, error) {
	if !f.HasMore {
		return nil, ErrNoMoreFeedItems
	}

	params := map[string]string{
		"aid":             "1988",
		"app_name":        "tiktok_web",
		"live_id":         "1",
		"device_platform": "web_pc",
		"channel":         "tiktok_web",
		"channel_id":      "87",
		"count":           "20",
		"max_time":        strconv.FormatInt(f.maxTime, 10),
		"action":          "load_more",
		"action_type":     "loadmore",
		"enter_source":    "web_live",
		"source_key":      "web_live",
		"req_from":        "live_mt_pc_web_rec_tab_refresh",
		"need_map":        "1",
	}

	body, err := f.t.sendRequest(&reqOptions{
		Endpoint: urlFeed,
		Query:    params,
		ExtraHeaders: map[string]string{
			"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
			"Referer":    "https://www.tiktok.com/live",
			"Origin":     "https://www.tiktok.com",
		},
	})
	if err != nil {
		return nil, err
	}

	var envelope struct {
		Data       json.RawMessage `json:"data"`
		StatusCode int             `json:"status_code"`
	}
	if err := json.Unmarshal(body, &envelope); err != nil {
		return nil, err
	}
	if len(bytes.TrimSpace(envelope.Data)) > 0 && bytes.TrimSpace(envelope.Data)[0] == '{' {
		var apiError struct {
			Message string `json:"message"`
			Prompts string `json:"prompts"`
		}
		if err := json.Unmarshal(envelope.Data, &apiError); err != nil {
			return nil, err
		}
		message := apiError.Message
		if message == "" {
			message = apiError.Prompts
		}
		return nil, fmt.Errorf("TikTok live feed returned status %d: %s", envelope.StatusCode, message)
	}

	var rsp FeedItem
	if err := json.Unmarshal(body, &rsp); err != nil {
		return nil, err
	}
	if rsp.StatusCode != 0 {
		return nil, fmt.Errorf("TikTok live feed returned status %d", rsp.StatusCode)
	}
	if rsp.Extra.HasMore {
		if _, ok := f.cursors[rsp.Extra.MaxTime]; ok {
			return nil, fmt.Errorf("TikTok live feed pagination cursor repeated: %d", rsp.Extra.MaxTime)
		}
		f.cursors[rsp.Extra.MaxTime] = struct{}{}
	}
	f.HasMore = rsp.Extra.HasMore
	f.maxTime = rsp.Extra.MaxTime
	for _, s := range rsp.LiveStreams {
		s.t = f.t
		// The feed's rid is an impression ID; the actual room ID is in Room.
		roomID := s.roomID()
		if roomID == "" {
			f.LiveStreams = append(f.LiveStreams, s)
			continue
		}
		if index, ok := f.seen[roomID]; ok {
			f.LiveStreams[index] = s
			continue
		}
		f.seen[roomID] = len(f.LiveStreams)
		f.LiveStreams = append(f.LiveStreams, s)
	}

	return &rsp, nil
}

// Track starts tracking the livestream obtained from the Feed, and returns
//
//	a Live instance, just as if you would start tracking the user with
//	tiktok.TrackUser(<user>).
func (s *LiveStream) Track() (*Live, error) {
	return s.t.TrackRoom(s.roomID())
}

func (s *LiveStream) roomID() string {
	if s.Room != nil {
		if s.Room.IDStr != "" {
			return s.Room.IDStr
		}
		if s.Room.ID != 0 {
			return strconv.FormatInt(s.Room.ID, 10)
		}
	}
	return s.Rid
}
