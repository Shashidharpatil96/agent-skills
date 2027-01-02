import java.util.*;
import org.springframework.boot.*;
import org.springframework.boot.context.properties.*;
import org.springframework.context.annotation.Configuration;

/** Prints what the real Spring Boot resolves. Arguments: profiles or "-", then ${...} expressions. */
public class Probe {
    @ConfigurationProperties("bind")
    public static class Bind {
        private String secret, ok, missing, initial = "code";
        private int count;
        private Nested nested, absent;
        private List<String> items;
        public void setSecret(String v) { secret = v; }
        public void setOk(String v) { ok = v; }
        public void setMissing(String v) { missing = v; }
        public void setInitial(String v) { initial = v; }
        public void setCount(int v) { count = v; }
        public void setNested(Nested v) { nested = v; }
        public void setAbsent(Nested v) { absent = v; }
        public void setItems(List<String> v) { items = v; }
        @Override public String toString() {
            return String.join("|", secret, ok, missing, initial, "" + count, "" + nested, "" + absent, "" + items);
        }
    }
    public static class Nested {
        private String a;
        public void setA(String v) { a = v; }
        @Override public String toString() { return "a=" + a; }
    }
    @Configuration
    @EnableConfigurationProperties(Bind.class)
    public static class App { }

    public static void main(String[] args) {
        SpringApplication app = new SpringApplication(App.class);
        app.setBannerMode(Banner.Mode.OFF);
        app.setLogStartupInfo(false);
        List<String> options = new ArrayList<>();
        if (!args[0].equals("-")) options.add("--spring.profiles.active=" + args[0]);
        if (!args[1].equals("-")) options.add("--spring.config.additional-location=" + args[1]);
        try (var context = app.run(options.toArray(String[]::new))) {
            var env = context.getEnvironment();
            System.out.println("active\t" + String.join(",", env.getActiveProfiles()));
            for (String text : Arrays.copyOfRange(args, 2, args.length)) {
                String value;
                try {
                    value = "=" + env.resolveRequiredPlaceholders(text);
                } catch (IllegalArgumentException missing) {
                    value = "FAILS";
                }
                System.out.println(text + "\t" + value);
            }
            System.out.println("bind\t" + context.getBean(Bind.class));
        }
    }
}
