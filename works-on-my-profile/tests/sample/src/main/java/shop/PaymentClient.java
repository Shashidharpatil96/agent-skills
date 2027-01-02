package shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class PaymentClient {

    private final String url;
    private final String refundUrl;
    private final int timeoutMs;

    public PaymentClient(
            @Value("${payment.url}") String url,
            @Value("${payment.refund-url}") String refundUrl,
            @Value("${payment.timeoutMs:2000}") int timeoutMs) {
        this.url = url;
        this.refundUrl = refundUrl;
        this.timeoutMs = timeoutMs;
    }
}
