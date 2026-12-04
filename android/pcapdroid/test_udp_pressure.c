/* Regression test for the capture engine, using the upstream zdtun loopback fixture. */
#define main upstream_stack_test_main
#include "tests/stack.c"
#undef main

static void check_tcp(test_ctx_t *ctx) {
    client_send(ctx, TH_ACK | TH_PUSH, stream, 4);
    process_events(ctx);
    assert(server_received_stream(ctx, 4));
    int start = ctx->rx_len;
    assert(send(ctx->server_sock, "pong", 4, 0) == 4);
    process_events(ctx);
    assert(ctx->rx_len == start + 4 && memcmp(client_rx + start, "pong", 4) == 0);
    client_ack(ctx);
}

int main(void) {
    test_ctx_t tcp;
    test_setup_with_mss(&tcp, 1000);
    check_tcp(&tcp);

    test_ctx_t udp = tcp;
    int sinks[255];
    struct sockaddr_in address = {.sin_family = AF_INET};
    socklen_t address_size = sizeof(address);
    for (unsigned i = 0; i < 255; ++i) {
        address.sin_addr.s_addr = htonl(0x7f020001u + i);
        sinks[i] = socket(AF_INET, SOCK_DGRAM, 0);
        assert(sinks[i] >= 0);
        assert(bind(sinks[i], (struct sockaddr *)&address, sizeof(address)) == 0);
        if (i == 0) {
            assert(getsockname(sinks[i], (struct sockaddr *)&address, &address_size) == 0);
            udp.server_port = ntohs(address.sin_port);
        }
        udp.server_ip.ip4 = address.sin_addr.s_addr;
        client_send_udp(&udp, "Q", 1);
        char byte = 0;
        assert(recv(sinks[i], &byte, 1, MSG_DONTWAIT) == 1 && byte == 'Q');
    }

    assert(tcp.num_rsts == 0);
    check_tcp(&tcp);
    test_teardown(&tcp);
    for (unsigned i = 0; i < 255; ++i)
        close(sinks[i]);
    return 0;
}
