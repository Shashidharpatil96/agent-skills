package shop;

import java.math.BigDecimal;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

public class PaymentProcessor {
    private static final Duration GATEWAY_TIMEOUT = Duration.ofSeconds(3);

    private final Gateway gateway;
    private final List<String> events = new ArrayList<>();

    public PaymentProcessor(Gateway gateway) {
        this.gateway = gateway;
    }

    public Receipt pay(String orderId, BigDecimal total) {
        String reference;
        try {
            reference = gateway.charge(orderId, total, GATEWAY_TIMEOUT);
        } catch (GatewayException e) {
            throw new CheckoutException("payment failed", e);
        }
        Receipt receipt = new Receipt(orderId, total, reference);
        events.add("order-paid:" + orderId);
        return receipt;
    }
}
