# 탐색 분야와 대표 학회

문헌을 찾을 분야를 고를 때 아래 목록을 사용한다. 학회 링크에서 연구 주제와 관련된 논문을 찾아 문제 정의, 적용 조건, 평가 방법을 확인한다.

| 분야 | 선택 ID | 대표 학회 |
| --- | --- | --- |
| 네트워크 | `network` | [SIGCOMM](https://www.sigcomm.org/events/sigcomm-conference), [NSDI](https://www.usenix.org/conferences/byname/178) |
| 스토리지 | `storage` | [FAST](https://www.usenix.org/conferences/byname/146) |
| 고성능 컴퓨팅(HPC) | `hpc` | [SC](https://supercomputing.org/conference-history/), [HPDC](https://hpdc.sci.utah.edu/), [CHEP](https://www.jlab.org/conference/CHEP2023) |
| 하드웨어·컴퓨터 구조 | `hardware` | [ISCA](https://www.iscaconf.org/), [MICRO](https://www.microarch.org/) |
| 데이터베이스 | `database` | [SIGMOD](https://www.sigmod.org/conferences/), [VLDB](https://www.vldb.org/pvldb/) |
| 데이터 마이닝 | `data-mining` | [KDD](https://kdd.org/conferences), [ICDM](https://www.computer.org/csdl/proceedings/1000179) |
| 머신러닝 시스템 | `ml-systems` | [MLSys](https://proceedings.mlsys.org/) |
| 알고리즘 | `algorithms` | [SODA](https://www.siam.org/conferences-events/past-event-archive/soda26/), [ALENEX](https://www.siam.org/conferences-events/past-event-archive/alenex26/) |
| 프로그래밍 언어 | `pl` | [PLDI](https://www.sigplan.org/Conferences/PLDI/), [POPL](https://www.sigplan.org/Conferences/POPL/) |
| 소프트웨어 공학 | `software-engineering` | [ICSE](https://www.icse-conferences.org/), [FSE](https://conf.researchr.org/series/fse) |
| 인간–컴퓨터 상호작용(HCI) | `hci` | [CHI](https://chi2026.acm.org/), [UIST](https://uist.acm.org/2026/archive/) |
| 보안 | `security` | [USENIX Security](https://www.usenix.org/conferences/byname/108), [ACM CCS](https://www.sigsac.org/ccs.html) |

같은 목록은 `python3 -m research_tool fields`로 조회할 수 있다. `ask`, `search`, `run`에서 `--field 분야ID`를 반복해 여러 분야를 선택한다. 목록 밖의 분야는 이름으로 지정할 수 있다.

후보를 문헌과 함께 검토하려면 논문 제목, URL, 관련 구절을 텍스트로 저장해 `ask --source 파일`로 첨부한다. 학회 목록은 탐색 범위를 정하는 데 쓰고, 후보의 근거는 입력한 자료에서 확인한다. [문헌 입력 방법](input_format.md)
