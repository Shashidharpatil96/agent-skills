package shop;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;

class OrderService {
    private static final Logger log = LoggerFactory.getLogger(OrderService.class);
    private final PaymentClient payments = new PaymentClient();
    private final ReceiptMailer mailer = new ReceiptMailer();
    private final ExecutorService workers;

    OrderService(ExecutorService workers) {
        this.workers = workers;
    }

    void accept(Order order) {
        workers.submit(() -> {
            MDC.put("traceId", order.traceId());
            try {
                process(order);
            } finally {
                MDC.clear();
            }
        });
    }

    private void process(Order order) {
        log.info("Received order {} from {}", order.id(), order.channel());
        if (order.amount() <= 0) {
            log.warn("Rejected order {}: amount must be positive", order.id());
            return;
        }
        log.info("Pricing order {}", order.id());
        String code = order.coupon().trim().toUpperCase();
        int total = code.isEmpty() ? order.amount() : order.amount() - 10;
        log.debug("Coupon '{}' applied to {}", code, order.id());
        log.info("Charging {} for order {} by {}", total, order.id(), order.method());
        CompletableFuture<String> charge = payments.charge(order.method(), total);
        String reference = charge.join();
        log.info("Charged order {}, reference {}", order.id(), reference);
        mailer.send(order);
        log.info("Order {} completed", order.id());
    }
}
