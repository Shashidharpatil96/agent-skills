package shop;

import java.math.BigDecimal;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class CheckoutService {
    private static final int MAX_ITEMS = 50;
    private static final Duration GATEWAY_TIMEOUT = Duration.ofSeconds(30);

    private final Gateway gateway;
    private final Map<String, Receipt> receipts = new HashMap<>();
    private final List<String> events = new ArrayList<>();

    public CheckoutService(Gateway gateway) {
        this.gateway = gateway;
    }

    @Transactional
    @Retryable(maxAttempts = 3)
    public Receipt checkout(String orderId, List<Item> items, String coupon) {
        if (orderId == null || orderId.isBlank()) {
            throw new IllegalArgumentException("orderId is required");
        }
        if (items.size() > MAX_ITEMS) {
            throw new IllegalArgumentException("too many items");
        }
        // The gateway charges twice if we call it again for a paid order.
        if (receipts.containsKey(orderId)) {
            return receipts.get(orderId);
        }
        BigDecimal total = BigDecimal.ZERO;
        for (Item item : items) {
            if (item.quantity() <= 0) {
                continue;
            }
            total = total.add(item.price().multiply(BigDecimal.valueOf(item.quantity())));
        }
        if ("WELCOME10".equals(coupon) && total.compareTo(new BigDecimal("100")) >= 0) {
            total = total.multiply(new BigDecimal("0.90"));
        }
        String reference;
        try {
            reference = gateway.charge(orderId, total, GATEWAY_TIMEOUT);
        } catch (GatewayException e) {
            events.add("payment-failed:" + orderId);
            throw new CheckoutException("payment failed", e);
        }
        Receipt receipt = new Receipt(orderId, total, reference);
        receipts.put(orderId, receipt);
        events.add("order-paid:" + orderId);
        return receipt;
    }

    @Transactional(readOnly = true)
    public Receipt find(String orderId) {
        Receipt receipt = receipts.get(orderId);
        if (receipt == null) {
            throw new IllegalArgumentException("unknown order " + orderId);
        }
        return receipt;
    }
}
