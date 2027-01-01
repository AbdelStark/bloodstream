// Measures a NATS JetStream file stream the way `bloodstream bench` measures bloodstream.
package main

import (
	"context"
	"flag"
	"fmt"
	"sort"
	"time"

	"github.com/nats-io/nats.go"
	"github.com/nats-io/nats.go/jetstream"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}

func main() {
	n := flag.Int("n", 1000000, "messages")
	lat := flag.Int("lat", 2000, "latency samples")
	size := flag.Int("size", 256, "bytes")
	conns := flag.Int("c", 8, "connections")
	inflight := flag.Int("p", 400, "messages in flight per connection")
	flag.Parse()
	ctx := context.Background()
	body := make([]byte, *size)
	nc, err := nats.Connect(nats.DefaultURL)
	must(err)
	js, err := jetstream.New(nc)
	must(err)
	_ = js.DeleteStream(ctx, "bench")
	_, err = js.CreateStream(ctx, jetstream.StreamConfig{Name: "bench", Subjects: []string{"bench.>"}, Storage: jetstream.FileStorage})
	must(err)
	took := make([]time.Duration, *lat)
	for i := range took {
		t := time.Now()
		_, err := js.Publish(ctx, "bench.load", body)
		must(err)
		took[i] = time.Since(t)
	}
	sort.Slice(took, func(a, b int) bool { return took[a] < took[b] })
	fmt.Printf("latency: p50 %v p99 %v\n", took[len(took)/2], took[len(took)*99/100])
	done := make(chan error)
	began := time.Now()
	for c := 0; c < *conns; c++ {
		go func() {
			nc, err := nats.Connect(nats.DefaultURL)
			must(err)
			defer nc.Close()
			js, err := jetstream.New(nc, jetstream.WithPublishAsyncMaxPending(*inflight))
			must(err)
			var futures []jetstream.PubAckFuture
			for i := 0; i < *n / *conns; i++ {
				f, err := js.PublishAsync("bench.load", body, jetstream.WithStallWait(30*time.Second))
				must(err)
				futures = append(futures, f)
			}
			<-js.PublishAsyncComplete()
			for _, f := range futures {
				select {
				case <-f.Ok():
				case err := <-f.Err():
					must(err)
				}
			}
			done <- nil
		}()
	}
	for c := 0; c < *conns; c++ {
		<-done
	}
	d := time.Since(began)
	fmt.Printf("publish: %d in %v, %.0f messages/s\n", *n, d, float64(*n)/d.Seconds())
	cons, err := js.OrderedConsumer(ctx, "bench", jetstream.OrderedConsumerConfig{})
	must(err)
	began = time.Now()
	got := 0
	total := *n + *lat
	end := make(chan bool)
	cc, err := cons.Consume(func(m jetstream.Msg) {
		got++
		if got == total {
			close(end)
		}
	}, jetstream.PullMaxMessages(10000))
	must(err)
	<-end
	cc.Stop()
	d = time.Since(began)
	fmt.Printf("read: %d in %v, %.0f messages/s\n", total, d, float64(total)/d.Seconds())
	must(js.DeleteStream(ctx, "bench"))
}
