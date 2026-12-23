package PassPlanDeployment {
    doc /* Deployment view: the demo as Docker Compose runs it on one host
         * (deploy/compose/docker-compose.yml, docs/design.md section 10.1). Topology only:
         * containers, images, host ports, storage, and which services each container uses.
         * CPU and memory limits are tuning values and stay in the Compose file. Kubernetes
         * (k8sContext in PassPlanStructure) is deferred to v2 (BD-100). Style, so that
         * docs/deployment.md can be generated and checked against the Compose file: every
         * container and store is a part of composeDeployment; a container's name is its
         * Compose service name in lowerCamelCase. */

    private import ScalarValues::*;
    private import PassPlanStructure::*;

    part def DockerHost {
        doc /* The one machine that runs Docker and the demo. Host ports are bound to
             * 127.0.0.1 only. */
    }
    part def Container {
        doc /* A Compose service: one container on the demo's network, non-root, with a
             * read-only root filesystem. Inside the network every application listens on
             * 8080. */
        attribute image : String { doc /* Image name, without its tag. */ }
        attribute hostPort : Integer [0..1] { doc /* Port on 127.0.0.1, if any. */ }
    }
    part def ApplicationContainer :> Container {
        doc /* One of the eight applications, built from the repository's Dockerfile. */
    }
    part def InfrastructureContainer :> Container {
        doc /* A service the applications use: broker, database or cache. */
    }
    part def OneShotContainer :> Container {
        doc /* Runs once at start-up and exits. */
    }
    part def Store {
        doc /* Storage that outlives a container. */
        attribute path : String { doc /* Host directory, or the named volume's name. */ }
    }
    part def HostDirectory :> Store {
        doc /* A directory of the repository, mounted into containers. */
    }
    part def NamedVolume :> Store {
        doc /* A Docker named volume; make clean deletes it. */
    }

    connection def Uses {
        doc /* The client container connects to the service container over the network. */
        end part client : Container;
        end part service : Container;
    }
    connection def ReadOnlyMount {
        doc /* The container mounts the store read-only. */
        end part container : Container;
        end part store : Store;
    }
    connection def ReadWriteMount {
        doc /* The container mounts the store read-write. */
        end part container : Container;
        end part store : Store;
    }

    part composeDeployment : DockerHost {
        doc /* The demo on one laptop: make up. */

        // Applications
        part passplanUi : ApplicationContainer {
            :>> image = "passplan/passplan-ui"; :>> hostPort = 8100;
        }
        part passplanExecutive : ApplicationContainer {
            :>> image = "passplan/passplan-executive"; :>> hostPort = 8101;
        }
        part passplanAdministrator : ApplicationContainer {
            :>> image = "passplan/passplan-administrator"; :>> hostPort = 8102;
        }
        part simClock : ApplicationContainer {
            :>> image = "passplan/sim-clock"; :>> hostPort = 8103;
        }
        part missionPlanning : ApplicationContainer {
            :>> image = "passplan/mission-planning"; :>> hostPort = 8104;
        }
        part commandControl : ApplicationContainer {
            :>> image = "passplan/command-control"; :>> hostPort = 8105;
        }
        part ground : ApplicationContainer {
            :>> image = "passplan/ground"; :>> hostPort = 8106;
        }
        part spacecraft : ApplicationContainer {
            :>> image = "passplan/spacecraft"; :>> hostPort = 8107;
        }

        // Infrastructure
        part kafka : InfrastructureContainer {
            doc /* Apache Kafka, one KRaft node; topics are not created automatically. */
            :>> image = "apache/kafka"; :>> hostPort = 19092;
        }
        part kafkaInit : OneShotContainer {
            doc /* Creates the topics, then exits; the applications wait for it. */
            :>> image = "apache/kafka";
        }
        part postgres : InfrastructureContainer {
            doc /* PostgreSQL: databases passplan_executive and passplan_administrator, one
                 * user each. */
            :>> image = "postgres"; :>> hostPort = 15432;
        }
        part redis : InfrastructureContainer {
            doc /* Redis with an append-only file; one ACL user per application, limited to
                 * its own key prefix. */
            :>> image = "redis"; :>> hostPort = 16379;
        }

        // Storage
        part content : HostDirectory {
            doc /* Templates, procedures and scenarios (ADR 0010). */
            :>> path = "content";
        }
        part loads : HostDirectory {
            doc /* The daily spc-load files mission-planning writes (ADR 0010). */
            :>> path = "data/loads";
        }
        part kafkaData : NamedVolume {
            doc /* Kafka's log: every topic's events. */
            :>> path = "kafka-data";
        }
        part postgresData : NamedVolume {
            doc /* Both databases. */
            :>> path = "postgres-data";
        }
        part redisData : NamedVolume {
            doc /* Redis's append-only file. */
            :>> path = "redis-data";
        }

        // Uses
        connection : Uses connect passplanUi to kafka;
        connection : Uses connect passplanUi to redis;
        connection : Uses connect passplanUi to passplanExecutive;
        connection : Uses connect passplanExecutive to kafka;
        connection : Uses connect passplanExecutive to redis;
        connection : Uses connect passplanExecutive to postgres;
        connection : Uses connect passplanAdministrator to kafka;
        connection : Uses connect passplanAdministrator to redis;
        connection : Uses connect passplanAdministrator to postgres;
        connection : Uses connect simClock to kafka;
        connection : Uses connect simClock to redis;
        connection : Uses connect missionPlanning to kafka;
        connection : Uses connect missionPlanning to redis;
        connection : Uses connect commandControl to kafka;
        connection : Uses connect commandControl to redis;
        connection : Uses connect ground to kafka;
        connection : Uses connect ground to redis;
        connection : Uses connect spacecraft to kafka;
        connection : Uses connect spacecraft to redis;
        connection : Uses connect kafkaInit to kafka;

        // Mounts
        connection : ReadOnlyMount connect passplanAdministrator to content;
        connection : ReadOnlyMount connect simClock to content;
        connection : ReadOnlyMount connect missionPlanning to content;
        connection : ReadOnlyMount connect spacecraft to content;
        connection : ReadWriteMount connect missionPlanning to loads;
        connection : ReadOnlyMount connect commandControl to loads;
        connection : ReadWriteMount connect kafka to kafkaData;
        connection : ReadWriteMount connect postgres to postgresData;
        connection : ReadWriteMount connect redis to redisData;

        // What runs where
        allocate demoSystem.ui to passplanUi;
        allocate demoSystem.passplanExecutive to passplanExecutive;
        allocate demoSystem.passplanAdministrator to passplanAdministrator;
        allocate demoSystem.simClock to simClock;
        allocate demoSystem.missionPlanning to missionPlanning;
        allocate demoSystem.commandControl to commandControl;
        allocate demoSystem.ground to ground;
        allocate demoSystem.spacecraft to spacecraft;
    }
}
