"""Runs the tool end to end on the sample application and on small applications made here."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'scripts' / 'works_on_my_profile.py'
JAVA = 'src/main/java/shop/'
RESOURCES = 'src/main/resources/'


def run(*arguments, cwd=ROOT):
    return subprocess.run([sys.executable, str(TOOL), *map(str, arguments)], cwd=cwd, capture_output=True, text=True)


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.dir)

    def write(self, **files):
        """java='...', base='...', prod='...', local='...', or any path with __ for /."""
        names = {'java': JAVA + 'Code.java', 'base': RESOURCES + 'application.yml'}
        for name, text in files.items():
            path = self.dir / names.get(name, f'{RESOURCES}application-{name}.yml')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text))

    def put(self, path, text):
        (self.dir / path).parent.mkdir(parents=True, exist_ok=True)
        (self.dir / path).write_text(textwrap.dedent(text))

    def check(self, *arguments):
        out = self.dir.parent / (self.dir.name + '.json')
        self.addCleanup(lambda: out.unlink(missing_ok=True))
        done = run('--json', out, *arguments, cwd=self.dir)
        self.assertIn(done.returncode, (0, 1), done.stderr)
        self.result = json.loads(out.read_text())
        self.text = done.stdout
        self.assertEqual(done.returncode, 1 if self.result['findings'] else 0)
        return {(f['kind'], f['key']): f for f in self.result['findings']}


class Sample(unittest.TestCase):
    def test_every_planted_problem_and_nothing_else(self):
        done = run('tests/sample', '--env', 'tests/sample/deploy/prod.yaml')
        self.assertEqual(1, done.returncode, done.stderr)
        for expected in ('  payment.refund-url\n    the application does not start',
                         '  receipts.max-attempts\n    the field is 0, and no error is raised',
                         '  payment.timeoutMs\n    the default is used: 2000',
                         '  DB_PASSWORD\n    Spring passes on the text ${DB_PASSWORD} as the value',
                         'DB_PASS  tests/sample/deploy/prod.yaml:18',
                         '  inventory.url\n    the value is http://localhost:8081',
                         '\n5 findings.'):
            self.assertIn(expected, done.stdout)

    def test_without_the_deployment_file_variables_are_listed_not_judged(self):
        done = run('tests/sample')
        self.assertNotIn('UNSET VARIABLE', done.stdout)
        self.assertIn('DB_PASSWORD  tests/sample/src/main/resources/application.yml:6', done.stdout)
        self.assertIn('KAFKA_BROKERS', done.stdout)
        self.assertIn('\n4 findings.', done.stdout)

    def test_local_profile_is_clean(self):
        done = run('tests/sample', '--profile', 'local')
        self.assertEqual(0, done.returncode, done.stdout)

    def test_explain(self):
        done = run('tests/sample', '--explain', 'payment.timeoutMs')
        self.assertIn('prod           not set, but payment.timeout-ms is set at', done.stdout)
        self.assertRegex(done.stdout, r'local +10000 ')
        self.assertIn('read by  tests/sample/src/main/java/shop/PaymentClient.java:16', done.stdout)


class Reads(Case):
    def test_kinds_of_reads(self):
        self.write(base='a: 1\n', prod='b: 1\n', java='''
            class Keys { static final String ROOT = "x."; static final String URL = ROOT + "url"; }
            // @Value("${in.comment}")
            /* @Value("${in.block}") */
            class Code {
                @Value("${" + Keys.URL + "}") String url;
                @Value("#{'${x.list}'.split(',')}") List<String> list;
                @Scheduled(cron = "${x.cron}") void tick() { }
                @Value("${x.safe:}") String safe;
                @Value("${x.spel:#{null}}") String spel;
                @Value("${" + unknown() + "}") String odd;
                void run() {
                    env.getProperty("x.lookup");
                    environment.getRequiredProperty("x.required");
                    env.getProperty("x.with-default", "d");
                    env.getProperty("x.typed", Integer.class);
                    Optional.ofNullable(env.getProperty("x.handled"));
                    String checked = env.getProperty("x.checked");
                    if (checked != null) { use(checked); }
                    System.getProperty("x.system");
                    String text = "@Value(\\"${in.string}\\")";
                }
            }''')
        found = self.check()
        self.assertEqual({'x.url', 'x.list', 'x.cron', 'x.lookup', 'x.required', 'x.typed'}, {key for _, key in found})
        self.assertEqual('the code gets null', found['MISSING', 'x.lookup']['effect'])
        self.assertEqual('the application does not start', found['MISSING', 'x.cron']['effect'])
        self.assertEqual(1, len(self.result['not_checked']))

    def test_code_that_does_not_run_in_the_profile_is_left_out(self):
        self.write(base='feature.on: false\n', prod='p: 1\n', local='feature.on: true\n', java='''
            @Profile("!prod") @Component class A { @Value("${a}") String a; }
            @Profile({"prod", "x"}) @Component class B { @Value("${b}") String b; }
            @Configuration class C {
                @Bean @Profile("local") X one(@Value("${c.one}") String s) { return null; }
                @Bean X two(@Value("${c.two}") String s) { return null; }
            }
            @ConditionalOnProperty("feature.on") @Component class D { @Value("${d}") String d; }
            @ConditionalOnProperty(name = "feature.on", havingValue = "false") class E { @Value("${e}") String e; }
            ''')
        self.assertEqual({'b', 'c.two', 'e'}, {key for _, key in self.check()})

    def test_switched_off(self):
        self.write(prod='p: 1\n', local='mail.enabled: true\n', java='''
            @ConditionalOnProperty(prefix = "mail", name = "enabled", havingValue = "true") class A { }
            @ConditionalOnProperty(value = "other.enabled", matchIfMissing = true) class B { }
            ''')
        self.assertEqual({('SWITCHED OFF', 'mail.enabled')}, set(self.check()))

    def test_configuration_properties(self):
        self.write(prod='''
            shop:
              name: x
              mail:
                host: smtp.example.com
              base-only: 1
            ''', local='''
            shop:
              page-size: 20
              mail:
                port: 25
              retry:
                max: 3
              tags: [a]
              limit: 9
              flag: true
            ''', java='''
            @Validated @ConfigurationProperties(prefix = "shop")
            class Shop extends Base {
                private static final int STATIC = 1;
                @NotBlank private String apiUrl;
                private int pageSize;
                private final Mail mail = new Mail();
                private Retry retry;
                private List<String> tags;
                private int limit = 5;
                private String neverSet;
                boolean flag;
                public String getApiUrl() { return apiUrl; }
                static class Mail { private String host; private int port; }
                record Retry(int max) { }
            }
            class Base { private String baseOnly; }
            ''')
        found = self.check()
        self.assertEqual({('MISSING', 'shop.api-url'), ('MISSING', 'shop.page-size'), ('MISSING', 'shop.mail.port'),
                          ('MISSING', 'shop.retry'), ('MISSING', 'shop.tags'), ('MISSING', 'shop.flag'),
                          ('FALLS BACK', 'shop.limit')}, set(found))
        self.assertIn('validation fails', found['MISSING', 'shop.api-url']['effect'])
        self.assertIn('the field is null', found['MISSING', 'shop.retry']['effect'])
        self.assertIn('the field is false', found['MISSING', 'shop.flag']['effect'])

    def test_configuration_properties_on_a_bean_method(self):
        self.write(prod='p: 1\n', local='box.size: 3\n', java='''
            class C { @Bean @ConfigurationProperties("box") public Box box() { return new Box(); } }
            class Box { private int size; }
            ''')
        self.assertEqual({('MISSING', 'box.size')}, set(self.check()))

    def test_typo_is_pointed_out(self):
        self.write(prod='payment.tiemout: 5\n', java='class A { @Value("${payment.timeout}") int t; }')
        facts = self.check()['MISSING', 'payment.timeout']['facts']
        self.assertTrue(any(f['label'] == 'similar' and 'payment.tiemout' in f['text'] for f in facts))

    def test_empty_value(self):
        self.write(prod='api.url:\n', local='api.url: http://x\n', java='class A { @Value("${api.url}") String t; }')
        self.assertEqual({('EMPTY', 'api.url')}, set(self.check()))

    def test_secrets_are_never_printed(self):
        self.write(prod='p: 1\n', local='''
            api.key: s3cr3t-one
            db.url: jdbc:x://user:s3cr3t-two@localhost/db?password=s3cr3t-three
            other.token: s3cr3t-four
            other.header: Bearer ${API_TOKEN:s3cr3t-seven}
            ''', java='''class A { @Value("${api.key:s3cr3t-five}") String k; @Value("${db.url}") String u;
                @Value("${jwt.secret:s3cr3t-six}") String j; }''')
        self.check('--all')
        self.assertIn('api.key', self.text)
        self.assertNotIn('s3cr3t', self.text + json.dumps(self.result))
        self.assertNotIn('s3cr3t', run('--explain', 'api.key', cwd=self.dir).stdout)


class Deployments(Case):
    def setUp(self):
        super().setUp()
        self.write(base='db.url: ${DB_URL}\ndb.user: ${DB_USER}\nplain: 1\n', prod='p: 1\n',
                   java='class A { @Value("${shop.item-price}") int p; @Value("${db.url}") String u; }')

    def kinds(self, name, text):
        self.put(name, text)
        return set(self.check('--profile', 'prod', '--env', name))

    def test_kubernetes_env_from(self):
        text = '''
            kind: Deployment
            spec: {template: {spec: {containers: [{name: a, envFrom: [{configMapRef: {name: used}}, {secretRef: {name: absent}}]}]}}}
            ---
            kind: ConfigMap
            metadata: {name: used}
            data:
              DB_URL: jdbc:x
              SHOP_ITEMPRICE: "5"
            ---
            kind: ConfigMap
            metadata:
              name: unused
            data:
              DB_USER: nobody
            '''
        self.assertEqual({('UNSET VARIABLE', 'DB_USER')}, self.kinds('k8s.yaml', text))
        self.assertIn('Not visible here: Secret absent', self.text)

    def test_config_file_inside_a_config_map(self):
        text = '''
            kind: ConfigMap
            metadata:
              name: shop
            data:
              application.yml: |
                shop:
                  itemPrice: 5
                db:
                  url: jdbc:x
                  user: me
            '''
        self.assertEqual(set(), self.kinds('k8s.yaml', text))
        out = run('--explain', 'shop.item-price', '--profile', 'prod', '--env', 'k8s.yaml', cwd=self.dir).stdout
        self.assertIn('k8s.yaml:8', out)

    def test_helm_compose_ecs_and_env_file(self):
        good = {
            'deployment.yaml': '''
                {{- if .Values.enabled }}
                kind: Deployment
                metadata:
                  name: {{ .Release.Name }}-shop
                  labels:
                    {{- include "shop.labels" . | nindent 4 }}
                spec:
                  containers:
                    - env:
                        - name: DB_URL
                          value: {{ .Values.db.url | quote }}
                        - name: DB_USER
                          value: "{{ .Values.db.user }}"
                        - name: SHOP_ITEM_PRICE
                          value: "1"
                {{- end }}
                ''',
            'values.yaml': 'env:\n  DB_URL: a\n  DB_USER: b\n  SHOP_ITEMPRICE: 3\n',
            'compose.yml': 'services:\n  shop:\n    environment:\n      - DB_URL=a\n      - DB_USER\n      - SHOP_ITEMPRICE=1\n',
            'task.json': json.dumps({'containerDefinitions': [{
                'environment': [{'name': 'DB_URL', 'value': 'a'}, {'name': 'SHOP_ITEMPRICE', 'value': '1'}],
                'secrets': [{'name': 'DB_USER', 'valueFrom': 'arn:x'}]}]}, indent=1),
            'prod.env': 'export DB_URL="a"\nDB_USER=b\nSHOP_ITEMPRICE=1\n',
        }
        for name, text in good.items():
            with self.subTest(name):
                self.assertEqual(set(), self.kinds(name, text))

    def test_remote_config_is_named(self):
        self.write(prod='spring.config.import: "optional:aws-parameterstore:/shop/"\n')
        self.check()
        self.assertIn('Not visible here: spring.config.import optional:aws-parameterstore:/shop/', self.text)

    def test_profile_comes_from_the_deployment(self):
        self.write(staging='s: 1\n')
        self.put('s.env', 'SPRING_PROFILES_ACTIVE=staging\n')
        self.check('--env', 's.env')
        self.assertEqual('staging', self.result['profile'])


class NewSince(Case):
    def git(self, *arguments):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.test', *arguments], cwd=self.dir, check=True,
                       capture_output=True)

    def test_only_what_the_branch_added(self):
        self.write(prod='a.url: x\nb.url: x\n', java='class A { @Value("${old}") String o; @Value("${a.url}") String a; }')
        self.git('init', '-q', '-b', 'main')
        self.git('add', '.')
        self.git('commit', '-qm', 'one')
        self.git('checkout', '-qb', 'work')
        self.write(prod='b.url: x\n', java='''class A { @Value("${old}") String o; @Value("${a.url}") String a;
                                               @Value("${fresh}") String f; }''')
        before = subprocess.run(['git', 'status', '--porcelain'], cwd=self.dir, capture_output=True).stdout
        # one read was added, and one property was removed from the config
        self.assertEqual({('MISSING', 'fresh'), ('MISSING', 'a.url')}, set(self.check('--new-since', 'main')))
        self.assertIn('2 new findings since main. 1 older one not shown.', self.text)
        self.assertEqual(before, subprocess.run(['git', 'status', '--porcelain'], cwd=self.dir, capture_output=True).stdout)


class Refusals(Case):
    def refused(self, text, *arguments):
        done = run(*arguments, cwd=self.dir)
        self.assertEqual(2, done.returncode, done.stdout)
        self.assertIn(text, done.stderr)
        self.assertEqual('', done.stdout)

    def test_nothing_to_check(self):
        self.refused('No src/main/resources')
        self.write(base='a: 1\n')
        self.refused('Say which profile')
        self.refused('No Java code', '--profile', 'default')

    def test_unreadable_config_is_not_called_clean(self):
        self.write(base='a: [1, 2\n', prod='b: 1\n', java='class A { }')
        self.refused('application.yml: line')

    def test_unknown_profile_base_and_file(self):
        self.write(base='a: 1\n', prod='b: 1\n', java='class A { }')
        self.refused('Profiles found: prod', '--profile', 'prdo')
        self.refused('does not exist', '--env', 'nope.yaml')
        self.refused('not a git repository', '--new-since', 'main')
        self.refused('is not set in any profile', '--explain', 'nope')

    def test_two_applications(self):
        for name in ('one', 'two'):
            self.put(f'{name}/{RESOURCES}application.yml', 'a: 1\n')
        self.refused('more than one application')

    def test_shared_module(self):
        for name in ('one', 'two'):
            self.put(f'{name}/{RESOURCES}application-prod.yml', 'a: 1\n')
        self.put('common/' + JAVA + 'C.java', 'class C { @Value("${shared.url}") String u; }')
        self.assertEqual({('MISSING', 'shared.url')}, set(self.check('one', '--also', 'common')))


if __name__ == '__main__':
    unittest.main()
