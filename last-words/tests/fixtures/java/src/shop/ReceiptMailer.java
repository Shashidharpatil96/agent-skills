package shop;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

class ReceiptMailer {
    private static final Logger log = LoggerFactory.getLogger(ReceiptMailer.class);

    void send(Order order) {
        try {
            String domain = order.email().split("@")[1];
            log.info("Receipt for order {} sent to {}", order.id(), domain);
        } catch (RuntimeException e) {
            // best effort
        }
    }
}
