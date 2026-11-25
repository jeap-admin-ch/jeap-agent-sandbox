import com.github.dockerjava.api.model.AccessMode;
import com.github.dockerjava.api.model.Bind;
import com.github.dockerjava.api.model.Volume;
import java.time.Duration;
import java.util.Map;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;

/** Offline API/lifecycle probe; deliberately does not claim JDBC/port-mapping support. */
public class MappedPostgresProbe {
    public static void main(String[] args) throws Exception {
        try (var postgres = new GenericContainer<>("postgres:17-alpine")
                .withImagePullPolicy(image -> false)
                .withNetworkMode("none")
                .withCreateContainerCmdModifier(command -> {
                    command.withUser("postgres");
                    command.getHostConfig()
                        .withCgroupnsMode("host")
                        .withBinds(new Bind("/proc", new Volume("/proc"), AccessMode.ro))
                        .withTmpFs(Map.of("/sys", "ro,nosuid,nodev,noexec"));
                })
                .withCommand("sh", "-ec", "initdb -D /tmp/pgdata --auth=trust >/tmp/initdb.log; "
                        + "exec postgres -D /tmp/pgdata -k /tmp -c listen_addresses=''")
                .waitingFor(Wait.forLogMessage(".*database system is ready to accept connections.*", 1))
                .withStartupTimeout(Duration.ofSeconds(45))) {
            postgres.start();
            var result = postgres.execInContainer("psql", "-h", "/tmp", "-U", "postgres", "-Atc", "SELECT 42");
            if (result.getExitCode() != 0 || !result.getStdout().trim().equals("42")) {
                throw new AssertionError(result.toString());
            }
            var sockets = postgres.execInContainer("sh", "-ec",
                "test ! -S /var/run/docker.sock; test ! -S /run/podman/podman.sock");
            if (sockets.getExitCode() != 0) throw new AssertionError("External engine socket visible");
            System.out.println("TESTCONTAINERS_POSTGRES_SELECT_42_OK");
        }
    }
}
