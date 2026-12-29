// Match the two-vCPU guest for tools that size worker pools from Node's OS API.
const os = require("node:os");
const cpus = os.cpus;
os.cpus = () => cpus().slice(0, 2);
const available = os.availableParallelism;
os.availableParallelism = () => typeof available === "function" ? Math.min(2, available()) : os.cpus().length;
