package webrtc

import (
	"testing"

	"github.com/AlexxIT/go2rtc/pkg/core"
	"github.com/pion/webrtc/v4"
	"github.com/stretchr/testify/require"
)

func TestRingOffer(t *testing.T) {
	api, err := NewAPI()
	require.NoError(t, err)
	for _, ring := range []bool{true, false} {
		pc, err := api.NewPeerConnection(webrtc.Configuration{})
		require.NoError(t, err)
		defer pc.Close()
		conn := NewConn(pc)
		offer := conn.CreateOffer
		if ring {
			offer = conn.CreateRingOffer
		}
		sdp, err := offer([]*core.Media{
			{Kind: core.KindAudio, Direction: core.DirectionSendRecv},
			{Kind: core.KindVideo, Direction: core.DirectionRecvonly},
		})
		require.NoError(t, err)
		require.Contains(t, sdp, "opus/48000")
		require.Contains(t, sdp, "a=sendrecv")
		require.Contains(t, sdp, "H264/90000")
		if ring {
			require.NotContains(t, sdp, "H265/90000")
		} else {
			require.Contains(t, sdp, "H265/90000")
		}
	}
}
