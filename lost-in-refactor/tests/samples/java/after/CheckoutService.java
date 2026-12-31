package shop;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class CheckoutService {
    private static final int MAX_ITEMS = 50;

    private final PriceCalculator priceCalculator;
    private final PaymentProcessor paymentProcessor;
    private final Map<String, Receipt> receipts = new HashMap<>();

    public CheckoutService(PriceCalculator priceCalculator, PaymentProcessor paymentProcessor) {
        this.priceCalculator = priceCalculator;
        this.paymentProcessor = paymentProcessor;
    }

    @Transactional
    public Receipt checkout(String orderId, List<Item> items, String coupon) {
        validate(orderId, items);
        if (receipts.containsKey(orderId)) {
            return receipts.get(orderId);
        }
        Receipt receipt = paymentProcessor.pay(orderId, priceCalculator.total(items, coupon));
        receipts.put(orderId, receipt);
        return receipt;
    }

    private void validate(String orderId, List<Item> items) {
        if (orderId == null) {
            throw new IllegalArgumentException("orderId is required");
        }
        if (items.size() > MAX_ITEMS) {
            throw new IllegalArgumentException("too many items");
        }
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
