package shop;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class Main {
    public static void main(String[] args) throws Exception {
        ExecutorService workers = Executors.newFixedThreadPool(8);
        OrderService service = new OrderService(workers);
        for (int i = 1; i <= 40; i++) {
            String coupon = i % 13 == 0 ? null : (i % 2 == 0 ? "save10" : "");   // 3 orders: null coupon
            String method = i == 9 || i == 22 ? "WALLET" : (i % 3 == 0 ? "UPI" : "CARD");
            String email = i == 17 || i == 30 ? "not-an-address" : "a@example.com";
            int amount = i == 5 || i == 28 ? 0 : 100 + i;
            String channel = i % 13 == 0 ? "partner-api" : "web";
            service.accept(new Order("ORD-" + i, String.format("%016x", 7919L * i), channel, amount, coupon, method, email));
            Thread.sleep(5);
        }
        Thread.sleep(1500);
        service.accept(new Order("ORD-41", String.format("%016x", 7919L * 41), "web", 50, "", "CARD", "a@example.com"));
        Thread.sleep(200);
        System.exit(0);
    }
}
