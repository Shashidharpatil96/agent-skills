package shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

/** Creates test orders on a developer machine. Never runs in prod, so its property may be missing there. */
@Component
@Profile("local")
public class OrderSimulator {

    @Value("${simulator.orders-per-minute:10}")
    private int ordersPerMinute;

    @Value("${simulator.customer}")
    private String customer;
}
