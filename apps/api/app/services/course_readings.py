"""Authored course readings. Each note belongs to an existing lesson and has its own citable source locator.

The three editions are identified in the course bibliography. Page numbers labelled PDF count from the first
page of the supplied edition. Printed paper starts are identified separately. Scholarly credits can also be
checked in the publishers' catalogues (10.1007/978-3-032-15931-1, 10.1007/978-3-032-17625-7 and
10.1002/9781394242399) and the QC+AI workshop programmes.
"""

COURSE_READINGS: dict[str, list[tuple[str, str, str]]] = {
    "nisq-reality-overview": [
        (
            "QC+AI 2025 · venue date and CCIS series",
            "QC+AI 2025 proceedings, PDF p. 1",
            "The first QC+AI workshop took place in Philadelphia, Pennsylvania, USA, on March 3, 2025. Its proceedings "
            "form volume 2813 of Communications in Computer and Information Science (CCIS).",
        ),
        (
            "QC+AI 2025 · volume editors",
            "QC+AI 2025 proceedings, PDF p. 1",
            "Shaukat Ali, Francisco Chicano and Alberto Moraglio edited the 2025 workshop volume (CCIS 2813).",
        ),
        (
            "QC+AI 2025 · CCIS series editors and affiliations",
            "QC+AI 2025 proceedings, PDF p. 2",
            "The CCIS series credits Gang Li of Deakin University’s School of Information Technology, Joaquim Filipe of "
            "the Polytechnic Institute of Setúbal and Zhiwei Xu of the Chinese Academy of Sciences as series editors.",
        ),
        (
            "QC+AI 2025 · edition identifiers and DOI",
            "QC+AI 2025 proceedings, PDF p. 5",
            "The 2025 proceedings have print ISBN 978-3-032-15930-4, eBook ISBN 978-3-032-15931-1 and DOI "
            "10.1007/978-3-032-15931-1.",
        ),
        (
            "QC+AI 2025 · submissions review and acceptance",
            "QC+AI 2025 proceedings, PDF p. 6",
            "QC+AI 2025 received 19 submissions. At least three reviewers assessed each under single-blind review. The "
            "workshop accepted 14 full papers, one short paper and one lightning talk for presentation. Seven full papers "
            "appear in the proceedings.",
        ),
        (
            "QC+AI 2025 · invited keynote speaker, affiliation, talk title and NISQ context",
            "QC+AI 2025 proceedings, PDF pp. 6 and 8",
            "The invited keynote speaker at QC+AI 2025 was Samuel Yen-Chi Chen of Wells Fargo.\n\nFurther context\n"
            "His talk, “Quantum Machine Learning: Bridging Quantum Computing and Artificial Intelligence”, examined the "
            "role of variational circuits in machine learning during the noisy intermediate-scale quantum (NISQ) era.",
        ),
        (
            "QC+AI 2026 · venue date and CCIS series",
            "QC+AI 2026 proceedings, PDF pp. 1, 5–9",
            "Singapore hosted the second QC+AI workshop on January 27, 2026. The proceedings are CCIS volume 2872, DOI "
            "10.1007/978-3-032-17625-7.",
        ),
        (
            "QC+AI 2026 · volume editors and programme committee chairs",
            "QC+AI 2026 proceedings, PDF pp. 1, 5–7; QC+AI 2025 proceedings, PDF p. 1",
            "The same three researchers edited both workshop volumes: Shaukat Ali, Francisco Chicano and Alberto "
            "Moraglio. The 2025 proceedings are CCIS 2813 and the 2026 proceedings are CCIS 2872. In 2026 the programme "
            "committee chairs were Ali (Simula Research Laboratory, Norway), Chicano (ITIS Software, University of "
            "Malaga, Spain) and Moraglio (University of Exeter, UK).",
        ),
        (
            "QC+AI 2026 · submissions review and acceptance",
            "QC+AI 2026 proceedings, PDF p. 6",
            "QC+AI 2026 received 17 submissions. Each had at least three reviewers in a single-blind process. Seven full "
            "papers and three lightning talks were accepted for presentation. The full papers form the proceedings.",
        ),
        (
            "QC+AI 2026 · invited keynote speaker institution title and examples",
            "QC+AI 2026 proceedings, PDF pp. 6 and 8",
            "The 2026 keynote uses autonomous vehicles and algorithmic traders seeking returns as examples of "
            "autonomous agents.\n\nFurther context\n"
            "Jayne Thompson of Nanyang Technological University in Singapore gave the keynote, “Saving Resources with "
            "Quantum Agents”. The driving example places a vehicle on busy streets.",
        ),
    ],
    "ai4qc-routing-and-optimization": [
        (
            "QUBISS · authors of the first paper in the 2026 volume",
            "QC+AI 2026 proceedings, PDF pp. 9–10",
            "The first paper in the 2026 proceedings starts on printed page 1. Its authors are Akihiro Yoshida, Keiichiro "
            "Yamamura, Hiroki Ishikura, Shinjiro Hirai, Ken Kawano, Yoshihiko Fujisawa and Katsuki Fujisawa.",
        ),
        (
            "QUBISS · first paper's informative subset selection problem and QUBO formulation",
            "QC+AI 2026 proceedings, PDF p. 10",
            "QUBISS selects an informative subset of image–text examples for fine-tuning a vision–language model. It "
            "formulates this selection as quadratic unconstrained binary optimization (QUBO).\n\nFurther context\n"
            "QUBISS stands for QUBO-based Informative Subset Selection. A binary variable records whether to keep a "
            "pair. The objective rewards useful examples and penalizes redundancy, using a task vector to estimate "
            "usefulness.",
        ),
        (
            "QUBISS · experimental results on MME benchmarks and comparison baseline",
            "QC+AI 2026 proceedings, PDF pp. 10, 12 and 19–20",
            "QUBISS uses COINCIDE as its reference approach for comparing two capabilities. MME-C is the cognition "
            "score and MME-P is the perception score. Read each score against the COINCIDE baseline for that "
            "capability; higher is better. With the E5-V feature extractor, QUBISS scored higher on cognition (349 "
            "versus 286) and lower on perception (1,336 versus 1,504). These are benchmark points, not percentage "
            "gains (Table 1, PDF p. 20). For LLaVA v1.5 the paper describes a one-fifth (20%) selection budget on the "
            "roughly 665,000-example instruction dataset. The selection procedure operates on image–text examples, "
            "and the authors retained the text-only examples.",
        ),
        (
            "Capacitated vehicle routing and graph shrinking · consecutive papers by the same authors in the proceedings",
            "QC+AI 2026 proceedings, PDF p. 9",
            "Monit Sharma and Hoong Chuin Lau wrote two consecutive papers in the 2026 proceedings: Hybrid Learning and "
            "Optimization Methods for Solving Capacitated Vehicle Routing Problem (printed p. 18) and Learning-Based "
            "Graph Shrinking for Quantum Optimization of Constrained Combinatorial Problems (printed p. 34).",
        ),
        (
            "Capacitated vehicle routing and graph shrinking · direct VQE baseline and qubit cost of slack variables",
            "QC+AI 2026 proceedings, PDF p. 27",
            "In the direct VQE baseline for capacitated vehicle routing, binary slack variables turn capacity "
            "inequalities into equalities. The resulting slack-based QUBO increases the number of qubits needed.",
        ),
        (
            "Capacitated vehicle routing and graph shrinking · Q-ALM and RL-Q-ALM subproblem solvers and penalty updates",
            "QC+AI 2026 proceedings, PDF pp. 1, 27, 29, 36 and 40",
            "The Singapore workshop's capacitated vehicle-routing paper at QC+AI 2026 distinguishes two parts of the "
            "algorithm. ALM stands for augmented Lagrangian method, a classical method that updates how the "
            "optimization handles constraints. In Q-ALM the classical loop and the quantum solver are separate: the "
            "loop calls the solver for a QUBO subproblem. VQE or QAOA can fill the solver role; neither is the ALM "
            "loop itself. The authors simulated VQE without hardware noise. Running on physical quantum hardware is "
            "future work. In RL-Q-ALM, Soft Actor–Critic tunes the Lagrange penalties for the vehicle-routing "
            "constraints.",
        ),
        (
            "Capacitated vehicle routing and graph shrinking · scope of the graph-shrinking method",
            "QC+AI 2026 proceedings, contents PDF p. 9 and PDF pp. 27, 29 and 43",
            "Sharma and Lau’s graph-shrinking study asks how much of a routing instance can be removed before solving it.",
        ),
        (
            "Graph shrinking · cited gate-model hardware and qubit counts",
            "QC+AI 2026 proceedings, PDF p. 43",
            "The graph-shrinking paper gives different qubit counts for the four gate-model processors. Sharma and "
            "Lau cite IBM Condor (1,121 qubits), IBM Osprey (433), Fujitsu–RIKEN (256) and Quantinuum Helios (98). "
            "Condor has more qubits than Helios in this list. These are the capacities cited by the authors to "
            "illustrate limits on problem size and connectivity; qubit count alone does not rank their performance.",
        ),
    ],
    "hybrid-applications-healthcare-vision": [
        (
            "QC+AI 2025 contents · printed starts for quantum GANs, quantum attention and jet tagging",
            "QC+AI 2025 proceedings, contents on PDF p. 9",
            "The 2025 contents use printed page numbers. The quantum GAN paper opens on p. 1. The quantum-attention "
            "vision transformer paper for high-energy physics begins on p. 16, and the hybrid graph neural network paper "
            "for jet tagging on p. 32.",
        ),
        (
            "QC+AI 2025 contents · printed starts for few-shot diffusion and neural compression",
            "QC+AI 2025 proceedings, contents on PDF p. 9",
            "In the 2025 contents, few-shot quantum diffusion begins on printed p. 46 and quantum implicit neural "
            "compression on p. 60.",
        ),
        (
            "QC+AI 2025 contents · printed starts for nested qubit routing and arc interdiction",
            "QC+AI 2025 proceedings, contents on PDF p. 9",
            "The final two entries in the 2025 proceedings treat nested qubit routing (printed p. 70) and arc "
            "interdiction in vehicle routing using quantum annealing (printed p. 82). PDF page numbers also count the "
            "front matter.",
        ),
        (
            "Quantum GAN study · authors",
            "QC+AI 2025 proceedings, PDF pp. 9–10",
            "James E. Steck, Elizabeth C. Behrman and Nathan L. Thompson wrote the 2025 quantum GAN paper on entanglement "
            "detection and image classification. It opens the proceedings on printed page 1.",
        ),
        (
            "Quantum GAN study · author's institutional affiliation",
            "QC+AI 2025 proceedings, PDF pp. 9–10",
            "James E. Steck’s listed institutional affiliation is Aerospace Engineering at Wichita State University in "
            "Wichita, Kansas 67260, USA.",
        ),
        (
            "Quantum GAN study · discriminator for entanglement detection and image classification",
            "QC+AI 2025 proceedings, PDF pp. 9–10",
            "The quantum generative adversarial network (QGAN) study examines a discriminator first on entanglement "
            "detection and then on image classification.",
        ),
        (
            "Few-shot quantum diffusion · authors and affiliations",
            "QC+AI 2025 proceedings, PDF pp. 55–56",
            "The few-shot quantum diffusion paper lists Ruhan Wang at Indiana University, and Ye Wang, Jing Liu and "
            "Toshiaki Koike-Akino at Mitsubishi Electric Research Laboratories (MERL).",
        ),
        (
            "Few-shot quantum diffusion · three QDM inference algorithms",
            "QC+AI 2025 proceedings, PDF pp. 55–56",
            "The few-shot paper introduces QDM-LGGI (label-guided generation inference), QDM-LGNAI (label-guided noise "
            "addition inference) and QDM-LGDI (label-guided denoising inference). The methods use different stages of "
            "diffusion to predict a test label.",
        ),
    ],
    "clinical-and-kernel-qcai-systems": [
        (
            "Acute hypotension study · authors and hybrid deep Q-learning framework",
            "QC+AI 2026 proceedings, PDF p. 59",
            "Hrvoje Kukina and Clemens Heitzinger of TU Wien in Vienna, Austria, studied short-horizon blood-pressure "
            "control using hybrid quantum–classical deep Q-learning. A variational quantum circuit transforms features "
            "inside the deep Q-network.",
        ),
        (
            "Acute hypotension study · Health Gym synthetic dataset and MIMIC-III cohort",
            "QC+AI 2026 proceedings, PDF p. 60",
            "A generative adversarial network (GAN) trained on a MIMIC-III intensive-care cohort generated the "
            "synthetic acute-hypotension data used in the study.\n\nFurther context\n"
            "The authors evaluated their method on Health Gym trajectories. The experiment evaluates a control method "
            "on data and does not establish a treatment recommendation.",
        ),
        (
            "Aneurysm imaging · quantum kernel paper authors and research problem",
            "QC+AI 2026 proceedings, PDF p. 75",
            "Sangeeta Yadav, Harshit Yadav, Anusheel Munshi and Roshan M Dsouza wrote Quantum Kernel Methods for Brain "
            "Aneurysm Risk Classification. The paper starts from a difficult imaging problem: small intracranial "
            "aneurysms are sparse in time-of-flight magnetic resonance angiography. Their location and limited "
            "annotations make segmentation challenging.",
        ),
    ],
    "representation-language-and-xai": [
        (
            "Word embeddings and graph explanations · QuCoWE authors title and approach",
            "QC+AI 2026 proceedings, PDF p. 92",
            "Rabimba Karanjai, Hemanth Hegadehalli Madhavarao, Lei Xu and Weidong Shi wrote QuCoWE: Quantum Contrastive "
            "Word Embeddings with Variational Circuits for Near-Term Quantum Devices. They learn word representations "
            "with a contrastive skip-gram objective and use fidelity to measure the similarity of encoded states.",
        ),
        (
            "Word embeddings and graph explanations · QGShap amplitude amplification and quadratic speedup",
            "QC+AI 2026 proceedings, PDF p. 110",
            "QGShap addresses explanations for graph neural networks. It uses amplitude amplification for coalition "
            "evaluation, claiming a quadratic speedup for that operation while retaining exact Shapley values on "
            "tractable graphs. This claim concerns the procedure for evaluating coalitions.",
        ),
    ],
    "hardware-constrained-qcai-models": [
        (
            "Industry hardware · definition of NISQ gate-model computing",
            "The Industry Use Cases, PDF p. 58",
            "The Industry volume calls the gate-based NISQ computer a significant milestone. NISQ means noisy "
            "intermediate-scale quantum. These gate-based machines manipulate qubits with gates, experience noise and "
            "decoherence, and lack full error correction.",
        ),
        (
            "Industry hardware · Majorana zero modes and topological qubits",
            "The Industry Use Cases, PDF p. 85",
            "The Industry volume describes Majorana zero modes as quasiparticle excitations in certain topological "
            "materials. Their proposed use is to encode robust qubits in topological quantum computing.\n\nFurther context\n"
            "These excitations occur at zero energy. The proposed protection concerns local disturbances.",
        ),
    ],
    "quantum-finance-programming-and-optimization": [
        (
            "Industry VQE · hybrid quantum/classical algorithm and its applications",
            "The Industry Use Cases, PDF p. 53",
            "The Industry volume uses the variational quantum eigensolver (VQE) to illustrate a hybrid "
            "quantum/classical algorithm. A quantum circuit prepares a trial state and measures its energy, while a "
            "classical optimizer updates the parameters. The chapter gives quantum chemistry and optimization as applications.",
        ),
        (
            "Industry QAOA · combinatorial optimization",
            "The Industry Use Cases, PDF p. 264",
            "The quantum approximate optimization algorithm (QAOA) seeks approximate solutions to combinatorial "
            "optimization problems. This is the application the Industry volume identifies for QAOA.",
        ),
        (
            "Industry D-Wave · annealing and QUBO problems",
            "The Industry Use Cases, PDF p. 180",
            "D-Wave is a quantum annealer that the Industry volume identifies as a platform for quadratic unconstrained "
            "binary optimization (QUBO) problems.\n\nFurther context\n"
            "Binary variables specify a configuration. The objective gives its energy. Annealing seeks low-energy "
            "configurations, including in landscapes with many local minima.",
        ),
    ],
    "industry-use-cases": [
        (
            "Industry preface · scope of the volume",
            "The Industry Use Cases, PDF p. 29",
            "The preface introduces the volume Quantum Computing and Artificial Intelligence: The Industry Use Cases. It "
            "invites readers to explore where quantum computing and artificial intelligence meet. The course of the book "
            "runs from computing fundamentals to networking, security and applications across industries.",
        ),
        (
            "Industry drug discovery · cost and timeline in chapters 1 and 12",
            "The Industry Use Cases, PDF pp. 95 and 349",
            "Drug development illustrates why the authors consider molecular simulation. Chapter 1 places the journey of "
            "a new compound to market at about ten years and two billion dollars. Chapter 12 gives a higher estimate: "
            "more than ten years and over 2.5 billion dollars. These are the chapters’ illustrative figures, not savings "
            "demonstrated by a quantum algorithm.",
        ),
        (
            "Industrial history · first industrial revolution and the 1784 mechanical weaving loom",
            "The Industry Use Cases, PDF p. 195",
            "The Industry volume describes the mechanical weaving loom of 1784 as a milestone of the first industrial "
            "revolution. It credits water and steam power with making mass production more efficient and less expensive.",
        ),
        (
            "Industry 4.0 · chapter authors and machine learning",
            "The Industry Use Cases, PDF p. 447",
            "Chapter 16, Quantum Machine Learning for Industry 4.0, is by Indu Bala, Kiran Ahuja and Maad M. Mijwil.",
        ),
        (
            "Industry 5.0 · chapter authors and human expertise",
            "The Industry Use Cases, PDF pp. 447 and 465",
            "Chapter 17 is the follow-on to chapter 16 in the Industry volume. Jihane Gharib and Youssef Gahi wrote "
            "chapter 17, Quantum Computing and AI Applications in Industry 5.0 Use Cases. They frame the use of quantum "
            "computing and AI in terms of collaboration between people and machines, combining human skills with "
            "advanced technology.",
        ),
        (
            "Grover search · Industry volume and quadratic query scaling",
            "The Industry Use Cases, PDF p. 49 and PDF pp. 51 and 88–89",
            "The Industry volume attributes a quadratic speedup to Grover’s algorithm for an unstructured search "
            "compared with classical search.\n\nFurther context\n"
            "With one marked item among N possibilities, the quantum query count grows on the order of the square root "
            "of N, compared with order N for classical search. The introductory chapter also says “fourfold”, but the "
            "scaling law gives no universal factor of four or fixed percentage.",
        ),
    ],
    "advanced-quantum-software-development": [
        (
            "Industry security · blockchain risks and Shor's algorithm",
            "The Industry Use Cases, PDF p. 148",
            "The Industry volume names Shor’s algorithm in its discussion of quantum threats to blockchain security. It "
            "lists double spending, majority (51%) attacks and forged signatures among the risks.\n\nFurther context\n"
            "Shor’s algorithm threatens existing public-key signature schemes, potentially exposing private keys. "
            "Attacks on consensus require different conditions from breaking a signature scheme.",
        ),
        (
            "Industry security · post-quantum mitigation chapter title and authors",
            "The Industry Use Cases, PDF p. 107",
            "Chapter 2 of the Industry volume is Post-Quantum Cryptography Methods, by M. Kundalakesi and M. Renuka Devi. "
            "It discusses post-quantum cryptography as a response to quantum threats.",
        ),
        (
            "Industry networks · chapter number title and first author",
            "The Industry Use Cases, PDF p. 237",
            "Chapter 7 is titled The Establishment of Quantum Networks. Its first author is Deepa S. Quantum "
            "communication networks and post-quantum algorithms address different engineering problems.",
        ),
    ],
}
