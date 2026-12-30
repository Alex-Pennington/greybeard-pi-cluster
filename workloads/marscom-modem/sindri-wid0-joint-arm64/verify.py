# SPDX-License-Identifier: GPL-3.0-or-later
from hashlib import sha256
import json
from pathlib import Path
import re
import math
import sys

EXPECTED = {
    'smoke': (39126409, 43, '215c00fd7131c3fea8cc29db8f02e8387cc5a30579ced21d4a2654d3be4f6eef', 'single'),
    'reproduction-4908586': (4908586, 30, '113baff53c6432870d84a8af5ce6de5a0f7bbe7cd235363c563dbfa2ca4c0cbb', 'dual'),
    'reproduction-39126401': (39126401, 58, 'fc0e4a98623938ee22aca3a044be9dffb5e2ad0fa256936728dad339901953dc', 'dual'),
    'reproduction-4903594': (4903594, 57, 'e2540f8e8ea43eda253ae25685a65efcc7bcb88f6db0b5279dd4e5ef1cb6b795', 'dual'),
    'reproduction-39126403': (39126403, 46, '16eef6e36a1ae60bc5fd04f6ad4ac7e2549ee6444b27989cc97940395aa9a065', 'dual'),
    'reproduction-39126404': (39126404, 46, '8332f28866a58bcbfc9f15c382eb151ea3e20eec21957de20250ddf4a951d514', 'dual'),
    'reproduction-4805684': (4805684, 44, 'd3411737c12839cdda20e7f85c824196f04ecd0653785795a416a09831033c1c', 'dual'),
    'reproduction-4804745': (4804745, 34, 'c375c5dafb7d2df619e3c271e086073b061e24b5920dc7af4d02829199dfacda', 'dual'),
    'reproduction-4801625': (4801625, 33, '3db0f6770836a49b1049711fee63d56fce61a719862e3b0bf6aff80b7fd3f824', 'dual'),
    'reproduction-39126407': (39126407, 27, '8007f3ab933dae8b6b265e8051d69f800af79e291641fb552eecb67f546d0385', 'null'),
    'reproduction-4905346': (4905346, 24, '32c295edad4c08fdf1af1365227ec0063c1d96fa6e26fa8824190e4f02ddef39', 'dual'),
    'reproduction-39126406': (39126406, 21, 'fd24f1ce6e8d8aef6bffcf94857b0d94874ada4a4f80382de11b45ee9ffef036', 'dual'),
    'reproduction-39126405': (39126405, 19, 'e4d85a1c68a9f8af71ac8b9d31b06ed655ed42e15834d984be9edb98dfdd66bd', 'dual'),
    'reproduction-39126402': (39126402, 18, '4d42d895cd5cc75d881efce89958f9d6876dc995038f80931e4fc2c7e7d295a2', 'dual'),
    'reproduction-39126408': (39126408, 13, '54ee2353e65dbeae782b2b811f8668ef8012a035e6724ed0451fb94abea67c9d', 'null'),
    'low-40126435': (40126435, 59, '4111122dde8d8cabad43001b147be748a3821a5b811cee22d7b2bf10bac694ba', 'dual'),
    'low-40126428': (40126428, 58, '5dfe7a43d945f82308d6f8ec3f8bf83b1cb93a0659b1e27ec845b8a46137ff36', 'dual'),
    'low-40126443': (40126443, 57, 'f15a9407b284a9c7a0edd4190797f107bc01cd11e4d1f685ca102b2370577316', 'dual'),
    'low-40126407': (40126407, 56, 'aa22974949e83beac8044d796a2586b067659a1858d67b2bde5e92abd40b0ac4', 'dual'),
    'low-40126412': (40126412, 55, 'd47ab1cedbdfdf384009f27eed94c380fefac233dabe1e4058bc40ded442b306', 'dual'),
    'low-40126429': (40126429, 55, 'b618b891233e7a6fb5eb27215d80f68e5b485d2ed01d0914fc3400b963f847c5', 'dual'),
    'low-40126401': (40126401, 53, 'fa949c589a74356c375cb164676b4bf50b0c94da9c2ac5bfd72617fb1f0688af', 'dual'),
    'low-40126433': (40126433, 52, 'd9c5daa22fe82cedc6884558b9f106d36036b71863f1f291fd3f6d5c3a866195', 'dual'),
    'low-40126409': (40126409, 51, '611f0551977c7b1c59ea46d7a8f216daebc18e15ef4d95eb5a9c752c635f27ec', 'dual'),
    'low-40126427': (40126427, 51, '1c052b3dec91eef3ba27ecda2cde4a0c7796334a0b23d7fdcd74bd2afa1c2402', 'dual'),
    'low-40126423': (40126423, 50, '3f1694026494c592236f4447f1eb8caf6ba184ff7d1f10930d98a21a80cc6e74', 'dual'),
    'low-40126417': (40126417, 49, '2eddeef62ff8da84b4262cd58c6a9f6e2acf2bcc79cb3692c8ba41dcd90d1273', 'dual'),
    'low-40126440': (40126440, 48, '95ded397692647440d62e3bb4cc383c8b0bf5d52cd0a64bf077eca4f9d54af9b', 'dual'),
    'low-40126413': (40126413, 46, 'b807a9987ec30248f9878114a4d79c61cb2d8392ea6aab1f2eac199ea773608d', 'dual'),
    'low-40126414': (40126414, 43, 'a96470ea117ce5c86206589c69ef97de5460e35f85321cbe6829efe2f00aa8c3', 'dual'),
    'low-40126418': (40126418, 43, '05ff3445a81d7ace28bc7be79c220631340ff1fa5725d2f412c16ea7a9fce6a2', 'dual'),
    'low-40126404': (40126404, 42, '2ddef7b010273a48ac4ee1554bb2b51c6c436b6f784c8910e3dd2572c9df9cf4', 'dual'),
    'low-40126410': (40126410, 42, 'abaab71ef68c734deefadd720f2967e99d26d66f57f06237c3c826f60abcc439', 'dual'),
    'low-40126434': (40126434, 42, '6adaf6d682e08ce4ab67eb67bb10fa403b5877b91cf3134c1368c291ccb67e04', 'dual'),
    'low-40126411': (40126411, 41, '95e262ce38f91ae21614842ade7b84d32c78709ad715747cd7dec5a4b01e37cd', 'dual'),
    'low-40126436': (40126436, 40, '738d077f48e2a41d68610dd8623fed54a88924be82e64d83f9db1bf87e715420', 'dual'),
    'low-40126442': (40126442, 40, '13de820a8ae8fb3acfea862661cc7a946668d300d974e80ca08eacc350e29af5', 'dual'),
    'low-40126447': (40126447, 40, '07abd048481cba4838102aeba6bee5be103aa5f7358e01d73f1c3e30b083d3aa', 'dual'),
    'low-40126430': (40126430, 37, '23e69fdf76eb21650ad0f4db87549a2e4283f5cb20e9c3cc236e20dba318a531', 'dual'),
    'low-40126402': (40126402, 33, '5013f6777e4458e7573d9b477e3ccc96c626aecde8c7a77c86cbf906cdb7c120', 'dual'),
    'low-40126406': (40126406, 33, '9b5491d9d4e9dd7072bde5c6bba0583cdaf0ed4d1cac059525c807943ffc7345', 'dual'),
    'low-40126408': (40126408, 31, '1e4c946a60d1df46736235e6df20409ff4c483b319fc522e686e5ff3774ec517', 'dual'),
    'low-40126439': (40126439, 31, '0b44be741af6335aa0a4bbdb5dc60880fe815fa8ecd039a2e2a2c79b71715d49', 'dual'),
    'low-40126446': (40126446, 30, '0de090407dfad80e0b68dac36022378fce85b6eb731e398df5dbf38e16c71693', 'dual'),
    'low-40126403': (40126403, 28, '9d0fa924c771af81d77bcf8380dc9bdb6f66ccc9eb4588663bd515ebc2a6c3c2', 'dual'),
    'low-40126444': (40126444, 28, 'e93e88715e655d583dba0d46c7014f6c904a18dccd37c0fb9d71985eda2cb51f', 'dual'),
    'low-40126416': (40126416, 27, '974394349a787555a7e1f2c7dec7d8606dc77551bd6735ddf41ab413e19cabe7', 'dual'),
    'low-40126415': (40126415, 26, '5bf7dd045ff86b1b7944884b661968149c72234fc7dcfa0720ca8bff5bc2c5c4', 'dual'),
    'low-40126432': (40126432, 25, '7173951dbe6f185d0be7a9564087248052d88640bd41d530e615777739c46113', 'dual'),
    'low-40126420': (40126420, 24, 'bdd26f20931a3ab97b7134fff4414399f8af06c14c01de4d7ebe0fcaf892b90d', 'dual'),
    'low-40126419': (40126419, 23, 'c56252feebf1f319185719dbd22fff03b4bdd3d22d8204b0c918846a0cfa0b23', 'dual'),
    'low-40126437': (40126437, 21, '3f1fd72569a7751b8784849b68665ced0c88d3c0546a388017d2183c8420bca6', 'dual'),
    'low-40126441': (40126441, 21, '0db14f4e1a09b91b880f7968c10b9cb8281cd9d5d4dd69a72c14139a84f244d2', 'dual'),
    'low-40126426': (40126426, 20, 'd29f08430c0925bb143d7b011ddc14b0764ec8abe761266ad9f1cd2e83a46999', 'dual'),
    'low-40126438': (40126438, 20, 'aff5ae037e8eb5cd6957056622fb4c72d0ee005c41d9b9c7edf60cc24f5e7f41', 'dual'),
    'low-40126405': (40126405, 17, 'c457f50a880eef25df39a9c45bda4b38b07dcdbbbca9a4e99f627372d00600b3', 'dual'),
    'low-40126421': (40126421, 17, '085c8dd7285f0f4b98587ad2a327cbaefc64675df190dafdec52b1fc90add5cb', 'dual'),
    'low-40126431': (40126431, 17, '6d530f618805c580471b2a87e5c3821c39b31c271d9e08c0419ffd3016c59310', 'dual'),
    'low-40126448': (40126448, 17, '422c80ffc0ea3a993b454b56d82e3a5cf0159a63669d4d07c577bce398744e27', 'dual'),
    'low-40126422': (40126422, 14, '55ab2b413b33499e3c9f5582687ae3efdb5154662bc3ff077745ce06a7f09637', 'dual'),
    'low-40126425': (40126425, 14, '5fce269b4d6f13ae9254ac8e57f3a69a20683e8c89147a11ed4c638c8f334305', 'dual'),
    'low-40126424': (40126424, 13, 'be0925bb7392227b1d837688dc97668249c4417cfc2315cd97237afee994ff75', 'dual'),
    'low-40126445': (40126445, 13, '4fe3163c3d4fe05c216fb677fce0824efc63a894ec89a3faed1e4f35ab139112', 'dual'),
    'high-40126435': (40126435, 59, '4111122dde8d8cabad43001b147be748a3821a5b811cee22d7b2bf10bac694ba', 'dual'),
    'high-40126428': (40126428, 58, '5dfe7a43d945f82308d6f8ec3f8bf83b1cb93a0659b1e27ec845b8a46137ff36', 'dual'),
    'high-40126443': (40126443, 57, 'f15a9407b284a9c7a0edd4190797f107bc01cd11e4d1f685ca102b2370577316', 'dual'),
    'high-40126407': (40126407, 56, 'aa22974949e83beac8044d796a2586b067659a1858d67b2bde5e92abd40b0ac4', 'dual'),
    'high-40126412': (40126412, 55, 'd47ab1cedbdfdf384009f27eed94c380fefac233dabe1e4058bc40ded442b306', 'dual'),
    'high-40126429': (40126429, 55, 'b618b891233e7a6fb5eb27215d80f68e5b485d2ed01d0914fc3400b963f847c5', 'dual'),
    'high-40126401': (40126401, 53, 'fa949c589a74356c375cb164676b4bf50b0c94da9c2ac5bfd72617fb1f0688af', 'dual'),
    'high-40126433': (40126433, 52, 'd9c5daa22fe82cedc6884558b9f106d36036b71863f1f291fd3f6d5c3a866195', 'dual'),
    'high-40126409': (40126409, 51, '611f0551977c7b1c59ea46d7a8f216daebc18e15ef4d95eb5a9c752c635f27ec', 'dual'),
    'high-40126427': (40126427, 51, '1c052b3dec91eef3ba27ecda2cde4a0c7796334a0b23d7fdcd74bd2afa1c2402', 'dual'),
    'high-40126423': (40126423, 50, '3f1694026494c592236f4447f1eb8caf6ba184ff7d1f10930d98a21a80cc6e74', 'dual'),
    'high-40126417': (40126417, 49, '2eddeef62ff8da84b4262cd58c6a9f6e2acf2bcc79cb3692c8ba41dcd90d1273', 'dual'),
    'high-40126440': (40126440, 48, '95ded397692647440d62e3bb4cc383c8b0bf5d52cd0a64bf077eca4f9d54af9b', 'dual'),
    'high-40126413': (40126413, 46, 'b807a9987ec30248f9878114a4d79c61cb2d8392ea6aab1f2eac199ea773608d', 'dual'),
    'high-40126414': (40126414, 43, 'a96470ea117ce5c86206589c69ef97de5460e35f85321cbe6829efe2f00aa8c3', 'dual'),
    'high-40126418': (40126418, 43, '05ff3445a81d7ace28bc7be79c220631340ff1fa5725d2f412c16ea7a9fce6a2', 'dual'),
    'high-40126404': (40126404, 42, '2ddef7b010273a48ac4ee1554bb2b51c6c436b6f784c8910e3dd2572c9df9cf4', 'dual'),
    'high-40126410': (40126410, 42, 'abaab71ef68c734deefadd720f2967e99d26d66f57f06237c3c826f60abcc439', 'dual'),
    'high-40126434': (40126434, 42, '6adaf6d682e08ce4ab67eb67bb10fa403b5877b91cf3134c1368c291ccb67e04', 'dual'),
    'high-40126411': (40126411, 41, '95e262ce38f91ae21614842ade7b84d32c78709ad715747cd7dec5a4b01e37cd', 'dual'),
    'high-40126436': (40126436, 40, '738d077f48e2a41d68610dd8623fed54a88924be82e64d83f9db1bf87e715420', 'dual'),
    'high-40126442': (40126442, 40, '13de820a8ae8fb3acfea862661cc7a946668d300d974e80ca08eacc350e29af5', 'dual'),
    'high-40126447': (40126447, 40, '07abd048481cba4838102aeba6bee5be103aa5f7358e01d73f1c3e30b083d3aa', 'dual'),
    'high-40126430': (40126430, 37, '23e69fdf76eb21650ad0f4db87549a2e4283f5cb20e9c3cc236e20dba318a531', 'dual'),
    'high-40126402': (40126402, 33, '5013f6777e4458e7573d9b477e3ccc96c626aecde8c7a77c86cbf906cdb7c120', 'dual'),
    'high-40126406': (40126406, 33, '9b5491d9d4e9dd7072bde5c6bba0583cdaf0ed4d1cac059525c807943ffc7345', 'dual'),
    'high-40126408': (40126408, 31, '1e4c946a60d1df46736235e6df20409ff4c483b319fc522e686e5ff3774ec517', 'dual'),
    'high-40126439': (40126439, 31, '0b44be741af6335aa0a4bbdb5dc60880fe815fa8ecd039a2e2a2c79b71715d49', 'dual'),
    'high-40126446': (40126446, 30, '0de090407dfad80e0b68dac36022378fce85b6eb731e398df5dbf38e16c71693', 'dual'),
    'high-40126403': (40126403, 28, '9d0fa924c771af81d77bcf8380dc9bdb6f66ccc9eb4588663bd515ebc2a6c3c2', 'dual'),
    'high-40126444': (40126444, 28, 'e93e88715e655d583dba0d46c7014f6c904a18dccd37c0fb9d71985eda2cb51f', 'dual'),
    'high-40126416': (40126416, 27, '974394349a787555a7e1f2c7dec7d8606dc77551bd6735ddf41ab413e19cabe7', 'dual'),
    'high-40126415': (40126415, 26, '5bf7dd045ff86b1b7944884b661968149c72234fc7dcfa0720ca8bff5bc2c5c4', 'dual'),
    'high-40126432': (40126432, 25, '7173951dbe6f185d0be7a9564087248052d88640bd41d530e615777739c46113', 'dual'),
    'high-40126420': (40126420, 24, 'bdd26f20931a3ab97b7134fff4414399f8af06c14c01de4d7ebe0fcaf892b90d', 'dual'),
    'high-40126419': (40126419, 23, 'c56252feebf1f319185719dbd22fff03b4bdd3d22d8204b0c918846a0cfa0b23', 'dual'),
    'high-40126437': (40126437, 21, '3f1fd72569a7751b8784849b68665ced0c88d3c0546a388017d2183c8420bca6', 'dual'),
    'high-40126441': (40126441, 21, '0db14f4e1a09b91b880f7968c10b9cb8281cd9d5d4dd69a72c14139a84f244d2', 'dual'),
    'high-40126426': (40126426, 20, 'd29f08430c0925bb143d7b011ddc14b0764ec8abe761266ad9f1cd2e83a46999', 'dual'),
    'high-40126438': (40126438, 20, 'aff5ae037e8eb5cd6957056622fb4c72d0ee005c41d9b9c7edf60cc24f5e7f41', 'dual'),
    'high-40126405': (40126405, 17, 'c457f50a880eef25df39a9c45bda4b38b07dcdbbbca9a4e99f627372d00600b3', 'dual'),
    'high-40126421': (40126421, 17, '085c8dd7285f0f4b98587ad2a327cbaefc64675df190dafdec52b1fc90add5cb', 'dual'),
    'high-40126431': (40126431, 17, '6d530f618805c580471b2a87e5c3821c39b31c271d9e08c0419ffd3016c59310', 'dual'),
    'high-40126448': (40126448, 17, '422c80ffc0ea3a993b454b56d82e3a5cf0159a63669d4d07c577bce398744e27', 'dual'),
    'high-40126422': (40126422, 14, '55ab2b413b33499e3c9f5582687ae3efdb5154662bc3ff077745ce06a7f09637', 'dual'),
    'high-40126425': (40126425, 14, '5fce269b4d6f13ae9254ac8e57f3a69a20683e8c89147a11ed4c638c8f334305', 'dual'),
    'high-40126424': (40126424, 13, 'be0925bb7392227b1d837688dc97668249c4417cfc2315cd97237afee994ff75', 'dual'),
    'high-40126445': (40126445, 13, '4fe3163c3d4fe05c216fb677fce0824efc63a894ec89a3faed1e4f35ab139112', 'dual'),
    'noise-40126435': (40126435, 59, '4111122dde8d8cabad43001b147be748a3821a5b811cee22d7b2bf10bac694ba', 'null'),
    'noise-40126428': (40126428, 58, '5dfe7a43d945f82308d6f8ec3f8bf83b1cb93a0659b1e27ec845b8a46137ff36', 'null'),
    'noise-40126443': (40126443, 57, 'f15a9407b284a9c7a0edd4190797f107bc01cd11e4d1f685ca102b2370577316', 'null'),
    'noise-40126407': (40126407, 56, 'aa22974949e83beac8044d796a2586b067659a1858d67b2bde5e92abd40b0ac4', 'null'),
    'noise-40126412': (40126412, 55, 'd47ab1cedbdfdf384009f27eed94c380fefac233dabe1e4058bc40ded442b306', 'null'),
    'noise-40126429': (40126429, 55, 'b618b891233e7a6fb5eb27215d80f68e5b485d2ed01d0914fc3400b963f847c5', 'null'),
    'noise-40126401': (40126401, 53, 'fa949c589a74356c375cb164676b4bf50b0c94da9c2ac5bfd72617fb1f0688af', 'null'),
    'noise-40126433': (40126433, 52, 'd9c5daa22fe82cedc6884558b9f106d36036b71863f1f291fd3f6d5c3a866195', 'null'),
    'noise-40126409': (40126409, 51, '611f0551977c7b1c59ea46d7a8f216daebc18e15ef4d95eb5a9c752c635f27ec', 'null'),
    'noise-40126427': (40126427, 51, '1c052b3dec91eef3ba27ecda2cde4a0c7796334a0b23d7fdcd74bd2afa1c2402', 'null'),
    'noise-40126423': (40126423, 50, '3f1694026494c592236f4447f1eb8caf6ba184ff7d1f10930d98a21a80cc6e74', 'null'),
    'noise-40126417': (40126417, 49, '2eddeef62ff8da84b4262cd58c6a9f6e2acf2bcc79cb3692c8ba41dcd90d1273', 'null'),
    'noise-40126440': (40126440, 48, '95ded397692647440d62e3bb4cc383c8b0bf5d52cd0a64bf077eca4f9d54af9b', 'null'),
    'noise-40126413': (40126413, 46, 'b807a9987ec30248f9878114a4d79c61cb2d8392ea6aab1f2eac199ea773608d', 'null'),
    'noise-40126414': (40126414, 43, 'a96470ea117ce5c86206589c69ef97de5460e35f85321cbe6829efe2f00aa8c3', 'null'),
    'noise-40126418': (40126418, 43, '05ff3445a81d7ace28bc7be79c220631340ff1fa5725d2f412c16ea7a9fce6a2', 'null'),
    'noise-40126404': (40126404, 42, '2ddef7b010273a48ac4ee1554bb2b51c6c436b6f784c8910e3dd2572c9df9cf4', 'null'),
    'noise-40126410': (40126410, 42, 'abaab71ef68c734deefadd720f2967e99d26d66f57f06237c3c826f60abcc439', 'null'),
    'noise-40126434': (40126434, 42, '6adaf6d682e08ce4ab67eb67bb10fa403b5877b91cf3134c1368c291ccb67e04', 'null'),
    'noise-40126411': (40126411, 41, '95e262ce38f91ae21614842ade7b84d32c78709ad715747cd7dec5a4b01e37cd', 'null'),
    'noise-40126436': (40126436, 40, '738d077f48e2a41d68610dd8623fed54a88924be82e64d83f9db1bf87e715420', 'null'),
    'noise-40126442': (40126442, 40, '13de820a8ae8fb3acfea862661cc7a946668d300d974e80ca08eacc350e29af5', 'null'),
    'noise-40126447': (40126447, 40, '07abd048481cba4838102aeba6bee5be103aa5f7358e01d73f1c3e30b083d3aa', 'null'),
    'noise-40126430': (40126430, 37, '23e69fdf76eb21650ad0f4db87549a2e4283f5cb20e9c3cc236e20dba318a531', 'null'),
    'noise-40126402': (40126402, 33, '5013f6777e4458e7573d9b477e3ccc96c626aecde8c7a77c86cbf906cdb7c120', 'null'),
    'noise-40126406': (40126406, 33, '9b5491d9d4e9dd7072bde5c6bba0583cdaf0ed4d1cac059525c807943ffc7345', 'null'),
    'noise-40126408': (40126408, 31, '1e4c946a60d1df46736235e6df20409ff4c483b319fc522e686e5ff3774ec517', 'null'),
    'noise-40126439': (40126439, 31, '0b44be741af6335aa0a4bbdb5dc60880fe815fa8ecd039a2e2a2c79b71715d49', 'null'),
    'noise-40126446': (40126446, 30, '0de090407dfad80e0b68dac36022378fce85b6eb731e398df5dbf38e16c71693', 'null'),
    'noise-40126403': (40126403, 28, '9d0fa924c771af81d77bcf8380dc9bdb6f66ccc9eb4588663bd515ebc2a6c3c2', 'null'),
    'noise-40126444': (40126444, 28, 'e93e88715e655d583dba0d46c7014f6c904a18dccd37c0fb9d71985eda2cb51f', 'null'),
    'noise-40126416': (40126416, 27, '974394349a787555a7e1f2c7dec7d8606dc77551bd6735ddf41ab413e19cabe7', 'null'),
    'noise-40126415': (40126415, 26, '5bf7dd045ff86b1b7944884b661968149c72234fc7dcfa0720ca8bff5bc2c5c4', 'null'),
    'noise-40126432': (40126432, 25, '7173951dbe6f185d0be7a9564087248052d88640bd41d530e615777739c46113', 'null'),
    'noise-40126420': (40126420, 24, 'bdd26f20931a3ab97b7134fff4414399f8af06c14c01de4d7ebe0fcaf892b90d', 'null'),
    'noise-40126419': (40126419, 23, 'c56252feebf1f319185719dbd22fff03b4bdd3d22d8204b0c918846a0cfa0b23', 'null'),
    'noise-40126437': (40126437, 21, '3f1fd72569a7751b8784849b68665ced0c88d3c0546a388017d2183c8420bca6', 'null'),
    'noise-40126441': (40126441, 21, '0db14f4e1a09b91b880f7968c10b9cb8281cd9d5d4dd69a72c14139a84f244d2', 'null'),
    'noise-40126426': (40126426, 20, 'd29f08430c0925bb143d7b011ddc14b0764ec8abe761266ad9f1cd2e83a46999', 'null'),
    'noise-40126438': (40126438, 20, 'aff5ae037e8eb5cd6957056622fb4c72d0ee005c41d9b9c7edf60cc24f5e7f41', 'null'),
    'noise-40126405': (40126405, 17, 'c457f50a880eef25df39a9c45bda4b38b07dcdbbbca9a4e99f627372d00600b3', 'null'),
    'noise-40126421': (40126421, 17, '085c8dd7285f0f4b98587ad2a327cbaefc64675df190dafdec52b1fc90add5cb', 'null'),
    'noise-40126431': (40126431, 17, '6d530f618805c580471b2a87e5c3821c39b31c271d9e08c0419ffd3016c59310', 'null'),
    'noise-40126448': (40126448, 17, '422c80ffc0ea3a993b454b56d82e3a5cf0159a63669d4d07c577bce398744e27', 'null'),
    'noise-40126422': (40126422, 14, '55ab2b413b33499e3c9f5582687ae3efdb5154662bc3ff077745ce06a7f09637', 'null'),
    'noise-40126425': (40126425, 14, '5fce269b4d6f13ae9254ac8e57f3a69a20683e8c89147a11ed4c638c8f334305', 'null'),
    'noise-40126424': (40126424, 13, 'be0925bb7392227b1d837688dc97668249c4417cfc2315cd97237afee994ff75', 'null'),
    'noise-40126445': (40126445, 13, '4fe3163c3d4fe05c216fb677fce0824efc63a894ec89a3faed1e4f35ab139112', 'null'),
}


def verify(task, seed, dest, code):
    assert code == '0'
    expected, size, truth, mode = EXPECTED[task]
    result = json.loads((Path(dest)/'result.json').read_text())
    assert set(result) == {'task','seed','wave','truth','stock','joint','votes'}
    assert result['task'] == task and result['truth'] == truth
    assert type(result['seed']) is int and result['seed'] == expected == int(seed)
    assert re.fullmatch('[0-9a-f]{64}', result['wave'])
    assert result['wave'] != sha256(b'').hexdigest()
    assert isinstance(result['votes'], list)
    for word, n, valid, change, phase, gain in result['votes']:
        assert all(type(x) is int for x in (word, n, valid, change))
        assert word >= 0 and 0 <= n <= 1536 and 0 <= change <= valid <= 1
        assert not valid or n > 0
        for gap in (phase, gain):
            if n < 2:
                assert gap is None
            else:
                assert type(gap) is float and math.isfinite(gap) and gap >= 0
                assert not valid or gap > 1e-8
    if result['stock']['digest'] != result['joint']['digest']:
        assert any(row[3] for row in result['votes'])
    for name in ('stock', 'joint'):
        r = result[name]
        ints = {'acq','wid','eom','end','blocks','cpu_ns','wall_ns','rss_kib','length','errors'}
        assert set(r) == ints | {'status','digest'}
        assert all(type(r[k]) is int for k in ints)
        assert all(r[k] in (0,1) for k in ('acq','wid','eom'))
        assert all(r[k] > 0 for k in ('cpu_ns','wall_ns','rss_kib'))
        assert r['blocks'] >= 0 and r['length'] >= 0
        assert (r['end'] >= 0 if r['eom'] else r['end'] == -1)
        assert re.fullmatch('[0-9a-f]{64}', r['digest'])
        assert (r['length'] == 0) == (r['digest'] == sha256(b'').hexdigest())
        if r['digest'] == truth:
            assert r['length'] == size
        comparable = mode != 'null' and r['eom'] and r['end'] == 8*size and r['length'] == size
        if comparable:
            assert 0 <= r['errors'] <= 8*size
            assert (r['errors'] == 0) == (r['digest'] == truth)
        else:
            assert r['errors'] == -1
        exact = comparable and r['acq'] and r['wid'] and r['digest'] == truth
        label = 'M' if not r['eom'] else 'E' if exact else 'W'
        assert r['status'] == label
        if task == 'smoke':
            assert label == 'E' and r['blocks'] == 10


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('enable assertions')
    verify(*sys.argv[1:])
