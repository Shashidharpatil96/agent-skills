package shop;

import java.util.concurrent.CompletableFuture;

class PaymentClient {
    /** WALLET payments never get an answer, like a provider that drops the connection. */
    CompletableFuture<String> charge(String method, int amount) {
        if (method.equals("DECLINE")) {
            throw new IllegalStateException("card declined");
        }
        return method.equals("WALLET") ? new CompletableFuture<>() : CompletableFuture.completedFuture("PAY-" + amount);
    }
}
