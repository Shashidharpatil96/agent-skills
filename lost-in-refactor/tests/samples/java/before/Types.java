package shop;

import java.math.BigDecimal;
import java.time.Duration;

interface Gateway {
    String charge(String orderId, BigDecimal amount, Duration timeout) throws GatewayException;
}

class GatewayException extends Exception {
}

class CheckoutException extends RuntimeException {
    CheckoutException(String message, Throwable cause) {
        super(message, cause);
    }
}

record Item(String sku, BigDecimal price, int quantity) {
}

record Receipt(String orderId, BigDecimal total, String reference) {
}

@interface Transactional {
    boolean readOnly() default false;
}

@interface Retryable {
    int maxAttempts();
}
